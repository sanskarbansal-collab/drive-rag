"""Incremental, asynchronous Drive -> index pipeline.

list -> diff against saved state -> (download -> parse -> chunk -> embed -> store) per file

Files run concurrently, CPU work runs in threads, and one bad file never stops
the others.
"""
import asyncio
import json
import logging
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field

from app.config import Settings
from app.connectors.google_drive import GOOGLE_DOC, SUPPORTED, DriveError, GoogleDriveConnector
from app.embedding.embedder import Embedder
from app.models import Chunk, DriveFile
from app.processing.chunker import chunk
from app.processing.parser import ParseError, parse
from app.search.base import VectorStore
from app.state import DocRecord, StateDB

log = logging.getLogger(__name__)
PIPELINE_VERSION = 1  # raise after changing parsing or chunking, to force a re-index


@dataclass
class SyncReport:
    added: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    metadata_only: list[str] = field(default_factory=list)  # renamed or moved
    deleted: list[str] = field(default_factory=list)
    skipped: list[dict] = field(default_factory=list)  # empty or unsupported
    failed: list[dict] = field(default_factory=list)
    unchanged: int = 0
    chunks_written: int = 0
    seconds: float = 0

    def summary(self) -> dict:
        return asdict(self)


class SyncService:
    def __init__(self, settings: Settings, state: StateDB, store: VectorStore, embedder: Embedder,
                 connector: Callable[[], GoogleDriveConnector] | None = None):
        self.s, self.state, self.store, self.embedder = settings, state, store, embedder
        self.connector = connector or (lambda: GoogleDriveConnector(settings))

    def _fingerprint(self) -> str:
        s = self.s
        return json.dumps([PIPELINE_VERSION, s.embedding_model, s.chunk_chars, s.chunk_overlap_chars,
                           s.ocr_enabled, s.vector_backend, s.opensearch_index, s.drive_folder_id])

    @property
    def index_version(self) -> int:
        """Changes whenever the index does. Part of the answer cache key."""
        return int(self.state.get_meta("index_version", "0"))

    def _bump(self) -> None:
        self.state.set_meta("index_version", str(self.index_version + 1))

    def _record(self, f: DriveFile) -> DocRecord:
        return DocRecord(
            doc_id=f.doc_id, file_name=f.file_name, path=f.path,
            folder=f.folders[-1] if f.folders else "",
            file_type=SUPPORTED.get(f.mime_type, "other"), modified_time=f.modified_time, link=f.link,
            archived=self.s.is_archived(f.folders), restricted=self.s.is_restricted(f.folders),
            version=f.modified_time if f.mime_type == GOOGLE_DOC else (f.md5 or f.modified_time))

    async def run(self, full: bool = False) -> SyncReport:
        started, report = time.monotonic(), SyncReport()
        async with self.connector() as drive:
            files = await drive.list_files()  # raises before anything is changed
            await asyncio.to_thread(self._prepare, full)
            known = self.state.documents()

            for doc_id in known.keys() - {f.doc_id for f in files}:
                await asyncio.to_thread(self.store.delete_document, doc_id)
                self.state.delete(doc_id)
                self._bump()
                report.deleted.append(self._label(known[doc_id]))

            gate = asyncio.Semaphore(self.s.sync_concurrency)

            async def worker(f: DriveFile):
                async with gate:
                    await self._sync_file(drive, f, known.get(f.doc_id), report)

            await asyncio.gather(*(worker(f) for f in files))
        report.seconds = round(time.monotonic() - started, 2)
        return report

    def _prepare(self, full: bool) -> None:
        """Start from an empty index if its settings changed or its data is gone."""
        lost = self.store.count() == 0 and any(r.chunks for r in self.state.documents().values())
        if full or lost or self.state.get_meta("fingerprint") != self._fingerprint():
            self.store.reset()
            self.state.clear_documents()
            self.state.set_meta("fingerprint", self._fingerprint())
            self._bump()

    @staticmethod
    def _label(r: DocRecord) -> str:
        return "(restricted file)" if r.restricted else r.path

    async def _sync_file(self, drive: GoogleDriveConnector, f: DriveFile, old: DocRecord | None,
                         report: SyncReport) -> None:
        new = self._record(f)
        label = self._label(new)
        try:
            if old and old.status != "error" and (old.version, old.file_type) == (new.version, new.file_type):
                new.status, new.detail, new.chunks, new.warnings = (
                    old.status, old.detail, old.chunks, old.warnings)
                if old == new:
                    report.unchanged += 1
                    return
                if new.chunks:
                    await asyncio.to_thread(self.store.update_metadata, f.doc_id, new.metadata())
                self.state.save(new)
                self._bump()
                report.metadata_only.append(
                    f"{self._label(old)} -> {label}" if old.path != new.path else label)
                return

            if f.mime_type not in SUPPORTED:
                new.status, new.detail = "unsupported", f"Unsupported type {f.mime_type}"
            else:
                data = await drive.download(f)
                try:
                    pieces, new.warnings = await asyncio.to_thread(self._process, data, new)
                except ParseError as e:
                    new.status, new.detail = "failed", str(e)
                else:
                    if pieces:
                        vectors = await asyncio.to_thread(
                            self.embedder.embed_documents, [c.embed_text for c in pieces])
                        await asyncio.to_thread(self.store.replace_document, f.doc_id, pieces, vectors)
                        new.chunks = len(pieces)
                        report.chunks_written += len(pieces)
                    else:
                        new.status, new.detail = "empty", "No text found"

            if new.status == "indexed":
                (report.updated if old else report.added).append(label)
            else:
                # The new version has no usable text, so the old text must not be served.
                if old and old.chunks:
                    await asyncio.to_thread(self.store.delete_document, f.doc_id)
                (report.failed if new.status == "failed" else report.skipped).append(
                    {"file": label, "reason": new.detail})
            self.state.save(new)
            self._bump()
        except Exception as e:  # download, storage or network trouble: retry on the next sync
            log.warning("Sync failed for doc %s: %r", f.doc_id, e)
            reason = str(e) if isinstance(e, DriveError) else type(e).__name__
            report.failed.append({"file": label, "reason": f"{reason} (will retry)"})
            # Permissions follow the new location at once, even though the content is old.
            keep = old or new
            keep.status, keep.detail = "error", reason
            if old and old.chunks and (old.restricted, old.archived) != (new.restricted, new.archived):
                try:
                    await asyncio.to_thread(self.store.update_metadata, f.doc_id, new.metadata())
                    for k, v in new.metadata().items():
                        setattr(keep, k, v)
                except Exception:
                    log.exception("Could not update access flags for doc %s", f.doc_id)
            self.state.save(keep)
            self._bump()

    def _process(self, data: bytes, r: DocRecord) -> tuple[list[Chunk], list[str]]:
        if not data.strip():
            return [], []
        doc = parse(data, r.file_type, self.s.ocr_enabled)
        pieces = chunk(doc, self.s.chunk_chars, self.s.chunk_overlap_chars)
        chunks = [Chunk(chunk_id=f"{r.doc_id}:{i}", doc_id=r.doc_id, text=p.text, title=doc.title,
                        heading=p.heading, page=p.page, **r.metadata()) for i, p in enumerate(pieces)]
        return chunks, doc.warnings
