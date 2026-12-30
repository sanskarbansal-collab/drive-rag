"""SQLite: what was synced (drives incremental sync) and the embedding cache."""
import json
import sqlite3
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (doc_id TEXT PRIMARY KEY, record TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS embeddings (key TEXT PRIMARY KEY, vector BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


@dataclass
class DocRecord:
    doc_id: str
    file_name: str
    path: str
    folder: str
    file_type: str
    modified_time: str
    link: str | None
    archived: bool
    restricted: bool
    version: str  # md5, or modifiedTime for Google Docs
    status: str = "indexed"  # indexed | empty | unsupported | failed | error (retried)
    detail: str = ""
    chunks: int = 0
    warnings: list[str] = field(default_factory=list)
    source: str = "gdrive"

    def metadata(self) -> dict:
        """The fields that are copied onto each chunk."""
        return {k: getattr(self, k) for k in (
            "file_name", "path", "folder", "file_type", "modified_time", "link",
            "archived", "restricted")}


class StateDB:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        with self._lock, self._db:
            self._db.executescript(SCHEMA)

    def documents(self) -> dict[str, DocRecord]:
        with self._lock:
            rows = self._db.execute("SELECT record FROM documents").fetchall()
        records = (DocRecord(**json.loads(r[0])) for r in rows)
        return {r.doc_id: r for r in records}

    def save(self, r: DocRecord) -> None:
        with self._lock, self._db:
            self._db.execute("REPLACE INTO documents VALUES (?, ?)",
                             (r.doc_id, json.dumps(asdict(r))))

    def delete(self, doc_id: str) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM documents WHERE doc_id = ?", (doc_id,))

    def clear_documents(self) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM documents")

    def get_meta(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self._db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else default

    def set_meta(self, key: str, value: str) -> None:
        with self._lock, self._db:
            self._db.execute("REPLACE INTO meta VALUES (?, ?)", (key, value))

    def get_embeddings(self, keys: list[str]) -> dict[str, np.ndarray]:
        found = {}
        with self._lock:
            for k in set(keys):
                row = self._db.execute("SELECT vector FROM embeddings WHERE key = ?", (k,)).fetchone()
                if row:
                    found[k] = np.frombuffer(row[0], dtype="float32")
        return found

    def put_embeddings(self, items: dict[str, np.ndarray]) -> None:
        with self._lock, self._db:
            self._db.executemany("REPLACE INTO embeddings VALUES (?, ?)",
                                 [(k, v.astype("float32").tobytes()) for k, v in items.items()])
