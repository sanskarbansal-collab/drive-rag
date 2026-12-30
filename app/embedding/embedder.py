"""Batched SentenceTransformers embeddings with a persistent cache."""
import hashlib
import threading

import numpy as np

from app.config import Settings
from app.state import StateDB

BGE_QUERY_PREFIX = "Represent this sentence for searching relevant passages: "


class Embedder:
    def __init__(self, settings: Settings, state: StateDB):
        self.name = settings.embedding_model
        self.batch_size = settings.embedding_batch_size
        self.state = state
        self._model = None
        self._lock = threading.Lock()  # the model is shared by worker threads

    def _encode(self, texts: list[str]) -> np.ndarray:
        with self._lock:
            if self._model is None:
                from sentence_transformers import SentenceTransformer
                self._model = SentenceTransformer(self.name)
            return np.asarray(self._model.encode(
                texts, batch_size=self.batch_size, normalize_embeddings=True,
                show_progress_bar=False), dtype="float32")

    def _key(self, text: str) -> str:
        return hashlib.sha256(f"{self.name}\0{text}".encode()).hexdigest()

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        """Embed in batches. Text seen before, in any file, is read from the cache."""
        keys = [self._key(t) for t in texts]
        known = self.state.get_embeddings(keys)
        missing = {k: t for k, t in zip(keys, texts) if k not in known}
        if missing:
            fresh = dict(zip(missing, self._encode(list(missing.values()))))
            self.state.put_embeddings(fresh)
            known |= fresh
        return np.stack([known[k] for k in keys])

    def embed_query(self, text: str) -> np.ndarray:
        prefix = BGE_QUERY_PREFIX if "bge" in self.name.lower() else ""
        return self._encode([prefix + text])[0]
