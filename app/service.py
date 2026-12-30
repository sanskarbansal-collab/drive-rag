"""Ties the parts together for the API."""
import asyncio
import json
import re
import time
from collections import OrderedDict
from dataclasses import asdict

from app.config import Settings
from app.embedding.embedder import Embedder
from app.llm.answer import Answer, generate
from app.llm.client import LLMClient
from app.models import Filters
from app.search.base import VectorStore, create_store
from app.search.retriever import retrieve
from app.state import StateDB
from app.sync import SyncService


class AnswerCache:
    """LRU with a time limit. Keys include the index version, so a sync that
    changes anything makes older answers unreachable."""

    def __init__(self, size: int, ttl: float):
        self.size, self.ttl = size, ttl
        self._items: OrderedDict[str, tuple[float, Answer]] = OrderedDict()

    def get(self, key: str) -> Answer | None:
        item = self._items.get(key)
        if item is None or time.monotonic() - item[0] > self.ttl:
            self._items.pop(key, None)
            return None
        self._items.move_to_end(key)
        return item[1]

    def put(self, key: str, value: Answer) -> None:
        self._items[key] = (time.monotonic(), value)
        self._items.move_to_end(key)
        while len(self._items) > self.size:
            self._items.popitem(last=False)


class RAGService:
    def __init__(self, settings: Settings, store: VectorStore | None = None,
                 embedder: Embedder | None = None, llm: LLMClient | None = None, connector=None):
        self.s = settings
        self.state = StateDB(settings.data_dir / "state.db")
        self.store = store or create_store(settings)
        self.embedder = embedder or Embedder(settings, self.state)
        self.llm = llm or LLMClient(settings)
        self.sync = SyncService(settings, self.state, self.store, self.embedder, connector)
        self.cache = AnswerCache(settings.answer_cache_size, settings.answer_cache_ttl_s)

    async def ask(self, query: str, filters: Filters, top_k: int) -> tuple[Answer, bool]:
        """Returns (answer, served_from_cache)."""
        normalized = re.sub(r"\s+", " ", query).strip().rstrip("?!. ").lower()
        key = json.dumps([normalized, asdict(filters), top_k, self.sync.index_version])
        if hit := self.cache.get(key):
            return hit, True
        hits = await asyncio.to_thread(retrieve, query, filters, top_k, self.store, self.embedder,
                                       self.s.similarity_margin)
        answer = await generate(query, hits, self.llm, self.s.max_context_chars)
        self.cache.put(key, answer)
        return answer, False
