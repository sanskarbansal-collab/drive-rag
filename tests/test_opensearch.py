"""Runs only if OPENSEARCH_TEST_URL is set, for example http://localhost:9200."""
import os
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.models import Filters
from app.search.opensearch_store import OpenSearchStore
from tests.conftest import SAMPLE

URL = os.getenv("OPENSEARCH_TEST_URL")
pytestmark = pytest.mark.skipif(not URL, reason="OPENSEARCH_TEST_URL is not set")


async def test_opensearch_backend_full_cycle(service, drive):
    store = OpenSearchStore(URL, "test-drive-chunks")
    store.reset()
    service.store = service.sync.store = store
    try:
        assert store.count() == 0 and store.keyword_search("x", 5, Filters()) == []
        r = await service.sync.run()
        assert store.count() == r.chunks_written

        hits = store.keyword_search("hotel limit G7 Tier 2", 5, Filters())
        assert any("G7, Tier 2" in c.text for c, _ in hits)
        vector = service.embedder.embed_query("Kaveri Logistics payment terms")
        chunk, score = store.vector_search(vector, 5, Filters())[0]
        assert "45 days" in chunk.text and 0 < score <= 1

        everything = Filters(include_archived=True, include_restricted=True)
        for search, q in ((store.keyword_search, "Chief Executive"), (
                store.vector_search, service.embedder.embed_query("Chief Executive"))):
            assert not any(c.restricted or c.archived for c, _ in search(q, 20, Filters()))
            assert any(c.restricted for c, _ in search(q, 20, everything))
        for f in (Filters(file_name="refund_policy.PDF"), Filters(folder="policies", file_type="pdf"),
                  Filters(modified_after="2026-01-01T00:00:00.000Z")):
            found = store.keyword_search("refund", 20, f)
            assert found and all(f.matches(c) for c, _ in found)

        drive.edit("Refund_Policy.pdf", (SAMPLE / "sync_changes/Refund_Policy.pdf").read_bytes())
        drive.rename("IT_Security_SOP.txt", "SOP-SEC-014.txt")
        drive.trash("Leave_Policy")
        await service.sync.run()
        refund = " ".join(c.text for c, _ in store.keyword_search("refund", 20, Filters()))
        assert "10 days" in refund and "14 days" not in refund
        names = {c.file_name for c, _ in store.keyword_search("laptop", 20, Filters())}
        assert "SOP-SEC-014.txt" in names and "IT_Security_SOP.txt" not in names
        assert not store.keyword_search("intern earned", 20, Filters(file_name="Leave_Policy"))
    finally:
        store.reset()


def test_concurrent_index_creation():
    store = OpenSearchStore(URL, "test-drive-race")
    try:
        for _ in range(3):
            store.reset()
            with ThreadPoolExecutor(8) as pool:
                list(pool.map(store._create, [8] * 8))  # raises if any worker fails
    finally:
        store.reset()
