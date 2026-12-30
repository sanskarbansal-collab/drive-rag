"""Hybrid retrieval: vector and keyword results merged with reciprocal rank fusion.

Vectors find paraphrases ("lost my computer"); BM25 finds exact codes, grades
and numbers ("SOP-SEC-014", "G7") that small embedding models blur together.
"""
import re

from app.embedding.embedder import Embedder
from app.models import Filters, Hit
from app.search.base import VectorStore

CANDIDATES = 20
RRF_K = 60
ALWAYS_KEEP = 2


def retrieve(query: str, filters: Filters, k: int, store: VectorStore, embedder: Embedder,
             margin: float = 0.1) -> list[Hit]:
    dense = store.vector_search(embedder.embed_query(query), CANDIDATES, filters)
    sparse = store.keyword_search(query, CANDIDATES, filters)
    hits: dict[str, Hit] = {}
    for is_dense, results in ((True, dense), (False, sparse)):
        for rank, (c, score) in enumerate(results):
            hit = hits.setdefault(c.chunk_id, Hit(c, 0.0, 0.0))
            hit.score += 1 / (RRF_K + rank + 1)
            if is_dense:
                hit.similarity = score

    # Current documents win ties over archived copies, and copies are shown once.
    ranked = sorted(hits.values(), key=lambda h: (-h.score, h.chunk.archived, h.chunk.path))
    unique, seen = [], set()
    for h in ranked:
        key = re.sub(r"\s+", " ", h.chunk.text.lower())
        if key not in seen:
            seen.add(key)
            unique.append(h)

    # Weak matches only slow the model down and distract it. The first two always
    # stay, so an exact keyword match with a low similarity is not lost.
    best = max((h.similarity for h in unique), default=0)
    return [h for i, h in enumerate(unique[:k]) if i < ALWAYS_KEEP or h.similarity >= best - margin]
