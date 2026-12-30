from typing import Protocol

import numpy as np

from app.config import Settings
from app.models import Chunk, Filters


class VectorStore(Protocol):
    """Both searches return (chunk, score), best first, with filters applied
    before ranking, so a filtered query still returns k results."""

    def replace_document(self, doc_id: str, chunks: list[Chunk], vectors: np.ndarray) -> None: ...
    def update_metadata(self, doc_id: str, metadata: dict) -> None: ...
    def delete_document(self, doc_id: str) -> None: ...
    def vector_search(self, vector: np.ndarray, k: int, f: Filters) -> list[tuple[Chunk, float]]: ...
    def keyword_search(self, query: str, k: int, f: Filters) -> list[tuple[Chunk, float]]: ...
    def count(self) -> int: ...
    def reset(self) -> None: ...


def create_store(s: Settings) -> VectorStore:
    if s.vector_backend == "opensearch":
        from app.search.opensearch_store import OpenSearchStore
        return OpenSearchStore(s.opensearch_url, s.opensearch_index)
    from app.search.faiss_store import FaissStore
    return FaissStore(s.data_dir / "chunks.db")
