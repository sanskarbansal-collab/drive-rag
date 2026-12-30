from app.llm.answer import NOT_FOUND, build_prompt, fit, focus_tables, generate
from app.models import Chunk, Hit
from app.search.text import snippet
from tests.conftest import ScriptedLLM

ROWS = [f"Grade: G{g}, Tier {t} | Hotel: {g}{t}00" for g in range(1, 6) for t in range(1, 4)]


def hit(text, doc="d", name="limits.pdf"):
    return Hit(Chunk(chunk_id=f"{doc}:{hash(text)}", doc_id=doc, text=text, title="", heading="", page=1,
                     file_name=name, path=name, folder="", file_type="pdf",
                     modified_time="2026-01-01T00:00:00.000Z", link=None, archived=False,
                     restricted=False), 1, 1)


TABLE = [hit("Intro line\n" + "\n".join(ROWS[:7])), hit("\n".join(ROWS[7:]))]


def rows_for(query):
    return [ln for _, t in focus_tables(query, TABLE) for ln in t.split("\n") if "|" in ln]


def test_large_tables_keep_only_the_best_rows():
    assert rows_for("hotel for G3 in tier 1") == [ROWS[6]]
    assert rows_for("hotel for G3 or G4 in tier 1") == [ROWS[6], ROWS[9]]
    assert rows_for("which grade has the highest hotel limit") == ROWS
    assert "Intro line" in focus_tables("G3 tier 1", TABLE)[0][1]


def test_small_tables_are_untouched():
    small = hit("\n".join(ROWS[:3]))
    assert focus_tables("G1 tier 1", [small]) == [(small, small.chunk.text)]


def test_context_budget_keeps_at_least_one():
    a, b = hit("x" * 60), hit("y" * 60)
    assert len(fit([(a, a.chunk.text), (b, b.chunk.text)], 100)) == 1
    assert len(fit([(a, a.chunk.text)], 10)) == 1


async def reply(query, hits, **kw):
    llm = ScriptedLLM()
    llm.reply = {"evidence": [], "found": True, "citations": []} | kw
    return await generate(query, hits, llm)


async def test_row_stitched_from_two_rows_is_rejected():
    # Real failure of a small model: the label of one row with the values of another.
    q = "which grade has the highest hotel limit"
    bad = await reply(q, TABLE, answer="3300", evidence=["Grade: G3, Tier 1 | Hotel: 3300"])
    assert bad.text == NOT_FOUND
    good = await reply(q, TABLE, answer="3100", evidence=["Grade: G3, Tier 1 | Hotel: 3100"])
    assert good.text == "3100"


async def test_citation_comes_from_the_evidence_not_the_model():
    a, b = hit("Passwords need 30 characters.", "a", "a.txt"), hit("CCTV is kept for 30 days.", "b", "b.txt")
    r = await reply("cctv", [a, b], answer="30 days", evidence=["CCTV is kept for 30 days."], citations=[1])
    assert [h.chunk.file_name for h in r.hits] == ["b.txt"]


def test_whole_document_questions_list_its_sections():
    h = hit("## Gifts\nDeclare them.\n## Data retention\n8 years.")
    h.chunk.title = "Compliance Policy"
    ask = lambda q: build_prompt(q, [(h, h.chunk.text)])  # noqa: E731
    assert "Gifts; Data retention" in ask("What are our company policies on compliance?")
    assert "Gifts; Data retention" not in ask("What is the compliance training policy?")


def test_snippet_shows_the_matching_row():
    text = "\n".join(ROWS)
    assert snippet(text, "hotel limit for grade G4 in Tier 2").startswith("Grade: G4, Tier 2 | Hotel: 4200")
    assert snippet("Refunds take 14 days.\nContact support.", "refund policy").startswith("Refunds take")
