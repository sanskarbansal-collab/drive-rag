"""OpenSearch backend: k-NN (HNSW) for vectors and BM25 for keywords."""
from dataclasses import asdict

from opensearchpy import NotFoundError, OpenSearch, RequestError, helpers

from app.models import Chunk, Filters

KEYWORDS = ("chunk_id", "doc_id", "path", "file_type", "link", "source")
LOWERCASED = ("file_name", "folder")
MIN_POOL = 100


class OpenSearchStore:
    def __init__(self, url: str, index: str):
        self.client = OpenSearch(url, timeout=60, max_retries=3, retry_on_timeout=True)
        self.index = index

    def _create(self, dim: int) -> None:
        if self.client.indices.exists(index=self.index):
            return
        props = {k: {"type": "keyword"} for k in KEYWORDS}
        props |= {k: {"type": "text", "analyzer": "english", "fields": {
            "raw": {"type": "keyword", "normalizer": "lowercase"}}} for k in LOWERCASED}
        props |= {k: {"type": "text", "analyzer": "english"} for k in ("text", "title", "heading")}
        props |= {
            "archived": {"type": "boolean"}, "restricted": {"type": "boolean"},
            "modified_time": {"type": "date"}, "page": {"type": "integer"},
            "vector": {"type": "knn_vector", "dimension": dim, "method": {
                "name": "hnsw", "engine": "lucene", "space_type": "cosinesimil"}},
        }
        try:
            self.client.indices.create(index=self.index, body={
                "settings": {"index": {"knn": True, "number_of_shards": 1, "number_of_replicas": 0}},
                "mappings": {"properties": props}})
        except RequestError as e:
            # Files are synced concurrently, so another worker may have created it first.
            if e.error != "resource_already_exists_exception":
                raise

    def replace_document(self, doc_id, chunks, vectors):
        self._create(vectors.shape[1])
        # Write the new chunks first, then drop leftovers, so the document never disappears.
        helpers.bulk(self.client, (
            {"_index": self.index, "_id": c.chunk_id, "_source": asdict(c) | {"vector": v.tolist()}}
            for c, v in zip(chunks, vectors)), refresh=True)
        self._delete({"bool": {"filter": [{"term": {"doc_id": doc_id}}],
                               "must_not": [{"ids": {"values": [c.chunk_id for c in chunks]}}]}})

    def update_metadata(self, doc_id, metadata):
        self.client.update_by_query(index=self.index, refresh=True, conflicts="proceed", body={
            "query": {"term": {"doc_id": doc_id}},
            "script": {"source": "ctx._source.putAll(params.m)", "params": {"m": metadata}}})

    def _delete(self, query: dict) -> None:
        try:
            self.client.delete_by_query(index=self.index, body={"query": query},
                                        refresh=True, conflicts="proceed")
        except NotFoundError:
            pass  # nothing has been indexed yet

    def delete_document(self, doc_id):
        self._delete({"term": {"doc_id": doc_id}})

    def reset(self):
        self.client.indices.delete(index=self.index, ignore_unavailable=True)

    def count(self):
        try:
            return self.client.count(index=self.index)["count"]
        except NotFoundError:
            return 0

    @staticmethod
    def _filter(f: Filters) -> dict:
        must = []
        if not f.include_archived:
            must.append({"term": {"archived": False}})
        if not f.include_restricted:
            must.append({"term": {"restricted": False}})
        for name in LOWERCASED:
            if getattr(f, name) is not None:
                must.append({"term": {f"{name}.raw": getattr(f, name)}})
        for name in ("file_type", "doc_id"):
            if getattr(f, name) is not None:
                must.append({"term": {name: getattr(f, name)}})
        if f.modified_after:
            must.append({"range": {"modified_time": {"gte": f.modified_after}}})
        return {"bool": {"filter": must}} if must else {"match_all": {}}

    def _search(self, query: dict, k: int) -> list[tuple[Chunk, float]]:
        try:
            r = self.client.search(index=self.index, body={
                "size": k, "query": query, "_source": {"excludes": ["vector"]}})
        except NotFoundError:
            return []
        return [(Chunk(**h["_source"]), h["_score"]) for h in r["hits"]["hits"]]

    def vector_search(self, vector, k, f):
        # HNSW is approximate and with a small k can miss the best match among many
        # near-identical chunks, so look at a wider pool and return the top k.
        hits = self._search({"knn": {"vector": {
            "vector": vector.tolist(), "k": max(k, MIN_POOL), "filter": self._filter(f)}}}, k)
        return [(c, 2 * s - 1) for c, s in hits]  # lucene scores cosine as (1 + cos) / 2

    def keyword_search(self, query, k, f):
        return self._search({"bool": {
            "must": [{"multi_match": {"query": query, "type": "most_fields",
                                      "fields": ["text", "title", "heading", "file_name"]}}],
            "filter": [self._filter(f)]}}, k)
