import asyncio

import httpx
import pytest

from app.api.main import create_app
from app.llm.answer import NOT_FOUND, numbers

KEY = {"X-Access-Key": "hr-key"}


@pytest.fixture
async def client(service):
    app = create_app(service)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            yield c


@pytest.fixture
async def synced(client):
    r = await client.post("/sync-drive", params={"wait": True})
    assert r.status_code == 200 and r.json()["status"] == "completed"
    return client


async def ask(client, query, headers=None, **body):
    r = await client.post("/ask", json={"query": query, **body}, headers=headers or {})
    assert r.status_code == 200, r.text
    return r.json()


async def test_sync_runs_in_background_and_calls_join(client):
    a, b = await asyncio.gather(client.post("/sync-drive"), client.post("/sync-drive"))
    assert a.status_code == 202 and a.json()["job_id"] == b.json()["job_id"]
    await client.post("/sync-drive", params={"wait": True})
    done = (await client.get(f"/sync-drive/{a.json()['job_id']}")).json()
    assert done["status"] == "completed" and len(done["result"]["added"]) == 12
    assert (await client.get("/sync-drive/nope")).status_code == 404


async def test_sync_error_is_reported(client, drive):
    drive.fail_next = [404]
    r = await client.post("/sync-drive", params={"wait": True})
    assert r.status_code == 502 and "404" in r.json()["error"]


async def test_answer_has_sources_and_is_cached_until_the_index_changes(synced, service, drive):
    service.llm.reply = {"found": True, "answer": "Within 14 days of delivery.", "citations": [1]}
    first = await ask(synced, "What is our refund policy?")
    assert first["sources"] == ["Refund_Policy.pdf"] and not first["cached"]
    assert first["citations"][0]["page"] == 1
    assert (await ask(synced, " what is our  refund policy "))["cached"]
    assert len(service.llm.prompts) == 1
    drive.trash("Leave_Policy")
    await synced.post("/sync-drive", params={"wait": True})
    assert not (await ask(synced, "What is our refund policy?"))["cached"]


async def test_archived_and_restricted_files_stay_out_of_the_prompt(synced, service):
    question = "refund policy version 1.0 restocking fee 5 percent"
    await ask(synced, question)
    assert "30 days of delivery" not in service.llm.prompts[-1]
    await ask(synced, question, filters={"include_archived": True})
    assert "30 days of delivery" in service.llm.prompts[-1]

    question = "Chief Executive salary"
    await ask(synced, question, KEY)
    assert "1,20,00,000" in service.llm.prompts[-1]
    for headers in ({}, {"X-Access-Key": "wrong"}):
        await ask(synced, question, headers)
        assert "1,20,00,000" not in service.llm.prompts[-1]
    # A client cannot switch the flag on itself.
    r = await synced.post("/ask", json={"query": "q", "filters": {"include_restricted": True}})
    assert r.status_code == 422


async def test_page_is_served(client):
    r = await client.get("/")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")


async def test_filters(synced, service):
    await ask(synced, "policy days", filters={"file_type": "gdoc"})
    assert "Compliance_Policy" in service.llm.prompts[-1] and ".pdf" not in service.llm.prompts[-1]
    await ask(synced, "policy days", filters={"folder": "hr"})
    assert "Compliance_Policy" not in service.llm.prompts[-1]
    empty = await ask(synced, "policy days", filters={"modified_after": "2030-01-01T00:00:00Z"})
    assert empty["answer"] == NOT_FOUND and empty["sources"] == []


@pytest.mark.parametrize("reply", [
    {"found": False, "answer": "maybe", "citations": []},
    {"found": True, "answer": "The refund window is 365 days.", "citations": [1]},
])
async def test_unsupported_answers_become_not_found(synced, service, reply):
    service.llm.reply = reply
    r = await ask(synced, "What is our refund policy?")
    assert r["answer"] == NOT_FOUND and r["sources"] == []


async def test_wrong_citation_is_corrected(synced, service):
    service.llm.reply = {"found": True, "answer": "INR 25,000 per employee", "citations": [99]}
    r = await ask(synced, "annual learning budget")
    assert r["sources"] == ["Employee_Handbook.pdf"]


async def test_documents_and_validation(synced):
    docs = {d["file_name"]: d for d in (await synced.get("/documents")).json()}
    assert docs["Board_Minutes_Locked.pdf"]["status"] == "failed"
    assert docs["Supplier_Email.txt"]["warnings"]
    assert docs["Refund_Policy.pdf"]["source"] == "gdrive"
    assert "Leadership_Compensation.txt" not in docs
    assert "Leadership_Compensation.txt" in (await synced.get("/documents", headers=KEY)).text
    assert (await synced.post("/ask", json={"query": "  "})).status_code == 422
    assert (await synced.get("/health")).json()["chunks"] > 40


def test_numbers():
    assert numbers("1. Pay INR 1,20,00,000 within 7.5 days") == {"12000000", "7.5"}
