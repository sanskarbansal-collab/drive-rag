from dataclasses import dataclass, field


@dataclass
class DriveFile:
    """One file as listed by Google Drive."""
    doc_id: str
    file_name: str
    mime_type: str
    modified_time: str
    md5: str | None = None
    size: int = 0
    link: str | None = None
    folders: list[str] = field(default_factory=list)  # path below the synced root

    @property
    def path(self) -> str:
        return "/".join([*self.folders, self.file_name])


@dataclass
class Block:
    """A structural unit of a parsed document."""
    kind: str  # "heading" | "text" | "table"
    text: str = ""
    page: int | None = None
    rows: list[list[str]] = field(default_factory=list)  # first row is the header


@dataclass
class ParsedDoc:
    title: str
    blocks: list[Block]
    warnings: list[str] = field(default_factory=list)


@dataclass
class Chunk:
    """What is embedded and stored. Metadata is flat so any backend can filter on it."""
    chunk_id: str
    doc_id: str
    text: str
    title: str
    heading: str
    page: int | None
    file_name: str
    path: str
    folder: str
    file_type: str
    modified_time: str
    link: str | None
    archived: bool
    restricted: bool
    source: str = "gdrive"

    @property
    def embed_text(self) -> str:
        """Title and heading give short chunks the context they lost when split.
        The file name is left out so that a rename needs no re-embedding."""
        prefix = " > ".join(p for p in (self.title, self.heading) if p)
        return f"{prefix}\n{self.text}" if prefix else self.text


@dataclass
class Filters:
    file_name: str | None = None
    folder: str | None = None
    file_type: str | None = None
    doc_id: str | None = None
    modified_after: str | None = None
    include_archived: bool = False
    include_restricted: bool = False  # set by the server from the access key only

    def matches(self, c: Chunk) -> bool:
        return (
            (self.include_archived or not c.archived)
            and (self.include_restricted or not c.restricted)
            and (self.file_name is None or c.file_name.lower() == self.file_name.lower())
            and (self.folder is None or c.folder.lower() == self.folder.lower())
            and (self.file_type is None or c.file_type == self.file_type)
            and (self.doc_id is None or c.doc_id == self.doc_id)
            and (self.modified_after is None or c.modified_time >= self.modified_after)
        )


@dataclass
class Hit:
    chunk: Chunk
    score: float  # fused rank score
    similarity: float  # cosine similarity (0 if found by keywords only)
