from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class AskFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_name: str | None = None
    folder: str | None = Field(None, description="Name of the folder that holds the file")
    file_type: Literal["pdf", "gdoc", "docx", "txt"] | None = None
    doc_id: str | None = None
    modified_after: datetime | None = None
    include_archived: bool = False


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    query: str = Field(min_length=1, max_length=2000)
    top_k: int | None = Field(None, ge=1, le=20)
    filters: AskFilters = AskFilters()


class Citation(BaseModel):
    file_name: str
    path: str
    doc_id: str
    page: int | None
    section: str
    link: str | None
    snippet: str


class AskResponse(BaseModel):
    answer: str
    sources: list[str]
    citations: list[Citation]
    cached: bool


class SyncJob(BaseModel):
    job_id: str
    status: Literal["running", "completed", "failed"]
    error: str | None = None
    result: dict | None = None


class Document(BaseModel):
    doc_id: str
    file_name: str
    path: str
    file_type: str
    source: str
    modified_time: str
    status: str
    detail: str
    chunks: int
    warnings: list[str]
    archived: bool
