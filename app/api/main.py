"""HTTP API. Run: uvicorn app.api.main:app"""
import asyncio
import logging
import secrets
import uuid
from collections import OrderedDict
from contextlib import asynccontextmanager
from datetime import timezone
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse

from app.api.schemas import AskRequest, AskResponse, Citation, Document, SyncJob
from app.config import get_settings
from app.connectors.google_drive import DriveError
from app.llm.client import LLMError
from app.models import Filters
from app.search.text import snippet
from app.service import RAGService

log = logging.getLogger(__name__)
MAX_JOBS = 50
PAGE = Path(__file__).with_name("index.html")


def create_app(service: RAGService | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.service = service or RAGService(get_settings())
        app.state.jobs = OrderedDict()
        app.state.running = None  # (job, task)
        yield
        if app.state.running:
            app.state.running[1].cancel()

    app = FastAPI(title="Drive RAG", version="1.0.0", lifespan=lifespan)

    def svc(request: Request) -> RAGService:
        return request.app.state.service

    def may_read_restricted(request: Request, x_access_key: str | None = Header(None)) -> bool:
        expected = svc(request).s.restricted_access_key
        return bool(expected and x_access_key
                    and secrets.compare_digest(expected.encode(), x_access_key.encode()))

    async def run_job(job: SyncJob, full: bool) -> None:
        try:
            report = await app.state.service.sync.run(full)
            job.result, job.status = report.summary(), "completed"
        except Exception as e:
            log.exception("Sync failed")
            job.error = str(e) if isinstance(e, DriveError) else f"Internal error: {type(e).__name__}"
            job.status = "failed"
        finally:
            app.state.running = None

    @app.get("/", include_in_schema=False)
    async def page():
        return FileResponse(PAGE)

    @app.post("/sync-drive", response_model=SyncJob, status_code=202)
    async def sync_drive(response: Response, wait: bool = False, full: bool = False):
        """Start a sync. Only one runs at a time; a second call joins the first.

        wait=true answers when the sync is done. full=true rebuilds the whole index.
        """
        if app.state.running is None:
            job = SyncJob(job_id=uuid.uuid4().hex[:12], status="running")
            app.state.jobs[job.job_id] = job
            while len(app.state.jobs) > MAX_JOBS:
                app.state.jobs.popitem(last=False)
            app.state.running = (job, asyncio.create_task(run_job(job, full)))
        job, task = app.state.running
        if wait:
            await asyncio.shield(task)
            response.status_code = 200 if job.status == "completed" else 502
        return job

    @app.get("/sync-drive/{job_id}", response_model=SyncJob)
    async def sync_status(job_id: str):
        if job_id not in app.state.jobs:
            raise HTTPException(404, "Unknown sync job")
        return app.state.jobs[job_id]

    @app.post("/ask", response_model=AskResponse)
    async def ask(body: AskRequest, service: RAGService = Depends(svc),
                  restricted: bool = Depends(may_read_restricted)):
        """Answer a question from the synced documents, with sources."""
        values = body.filters.model_dump()
        if after := values["modified_after"]:
            after = after if after.tzinfo else after.replace(tzinfo=timezone.utc)
            values["modified_after"] = after.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        filters = Filters(**values, include_restricted=restricted)
        try:
            answer, cached = await service.ask(body.query, filters, body.top_k or service.s.top_k)
        except LLMError as e:
            raise HTTPException(503, str(e)) from e
        chunks = [h.chunk for h in answer.hits]
        return AskResponse(
            answer=answer.text, cached=cached,
            sources=list(dict.fromkeys(c.file_name for c in chunks)),
            citations=[Citation(file_name=c.file_name, path=c.path, doc_id=c.doc_id, page=c.page,
                                section=c.heading, link=c.link, snippet=snippet(c.text, body.query)) for c in chunks])

    @app.get("/documents", response_model=list[Document])
    async def documents(service: RAGService = Depends(svc),
                        restricted: bool = Depends(may_read_restricted)):
        """Every file seen in Drive, with its status and any problem found."""
        records = sorted(service.state.documents().values(), key=lambda r: r.path)
        return [Document(**{k: getattr(r, k) for k in Document.model_fields})
                for r in records if restricted or not r.restricted]

    @app.get("/health")
    async def health(service: RAGService = Depends(svc)):
        try:
            chunks = await asyncio.to_thread(service.store.count)
        except Exception as e:
            raise HTTPException(503, f"Vector store unavailable: {type(e).__name__}") from e
        return {"status": "ok", "backend": service.s.vector_backend, "chunks": chunks,
                "llm_model": service.s.llm_model}

    return app


app = create_app()
