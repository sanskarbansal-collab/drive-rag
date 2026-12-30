"""FAISS for vectors, BM25 for keywords, SQLite for persistence.

The index is exact (IndexFlatIP) and rebuilt in memory after a write. That is
fast up to roughly 100k chunks; use the OpenSearch backend beyond that.
"""
import json
import math
import sqlite3
import threading
from collections import Counter
from dataclasses import asdict
from pathlib import Path

import faiss
import numpy as np

from app.models import Chunk, Filters
from app.search.text import tokenize


class FaissStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute("CREATE TABLE IF NOT EXISTS chunks (chunk_id TEXT PRIMARY KEY, "
                         "doc_id TEXT NOT NULL, data TEXT NOT NULL, vector BLOB NOT NULL)")
        self._lock = threading.RLock()
        self._dirty = True

    def _write(self, *statements: tuple[str, list[tuple]]) -> None:
        with self._lock:
            with self._db:  # one transaction
                for sql, rows in statements:
                    self._db.executemany(sql, rows)
            self._dirty = True

    def replace_document(self, doc_id, chunks, vectors):
        self._write(
            ("DELETE FROM chunks WHERE doc_id = ?", [(doc_id,)]),
            ("INSERT INTO chunks VALUES (?, ?, ?, ?)", [
                (c.chunk_id, doc_id, json.dumps(asdict(c)), v.astype("float32").tobytes())
                for c, v in zip(chunks, vectors)]))

    def update_metadata(self, doc_id, metadata):
        with self._lock:
            rows = self._db.execute(
                "SELECT chunk_id, data FROM chunks WHERE doc_id = ?", (doc_id,)).fetchall()
            self._write(("UPDATE chunks SET data = ? WHERE chunk_id = ?", [
                (json.dumps(json.loads(data) | metadata), cid) for cid, data in rows]))

    def delete_document(self, doc_id):
        self._write(("DELETE FROM chunks WHERE doc_id = ?", [(doc_id,)]))

    def reset(self):
        self._write(("DELETE FROM chunks WHERE 1 = ?", [(1,)]))

    def count(self):
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]

    def _refresh(self) -> None:
        if not self._dirty:
            return
        rows = self._db.execute("SELECT data, vector FROM chunks ORDER BY chunk_id").fetchall()
        self._chunks = [Chunk(**json.loads(d)) for d, _ in rows]
        self._index = None
        if rows:
            matrix = np.stack([np.frombuffer(v, dtype="float32") for _, v in rows])
            self._index = faiss.IndexFlatIP(matrix.shape[1])
            self._index.add(matrix)
        self._terms = [Counter(tokenize(f"{c.file_name} {c.embed_text}")) for c in self._chunks]
        self._lengths = [sum(t.values()) for t in self._terms]
        self._doc_freq = Counter(w for t in self._terms for w in t)
        self._dirty = False

    def vector_search(self, vector, k, f):
        with self._lock:
            self._refresh()
            allowed = [i for i, c in enumerate(self._chunks) if f.matches(c)]
            if not allowed:
                return []
            params = faiss.SearchParameters(sel=faiss.IDSelectorBatch(np.array(allowed, dtype="int64")))
            scores, ids = self._index.search(
                vector.reshape(1, -1).astype("float32"), min(k, len(allowed)), params=params)
            return [(self._chunks[i], float(s)) for i, s in zip(ids[0], scores[0]) if i >= 0]

    def keyword_search(self, query, k, f, k1=1.5, b=0.75):
        with self._lock:
            self._refresh()
            n = len(self._chunks)
            average = (sum(self._lengths) / n if n else 0) or 1
            scored = []
            for c, terms, length in zip(self._chunks, self._terms, self._lengths):
                if not f.matches(c):
                    continue
                score = 0.0
                for w in set(tokenize(query)):
                    if tf := terms.get(w, 0):
                        df = self._doc_freq[w]
                        idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
                        score += idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * length / average))
                if score > 0:
                    scored.append((c, score))
            return sorted(scored, key=lambda x: -x[1])[:k]
