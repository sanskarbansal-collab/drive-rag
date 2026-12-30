# Drive RAG

Ask questions about the documents in a Google Drive folder and get answers with sources.

Drive RAG syncs PDFs, Google Docs, Word and text files from Drive, splits them into chunks, embeds
them, and answers questions with a local or hosted LLM. It is an HTTP API built with
FastAPI, with one small web page.

- **Demo video:** [docs/demo.mp4](docs/demo.mp4)
- **Sample queries and outputs:** [docs/sample_queries.md](docs/sample_queries.md)

## Architecture

```mermaid
flowchart LR
    subgraph sync["POST /sync-drive"]
        D[(Google Drive)] --> C[connectors<br>list, diff, download]
        C --> P[processing<br>parse, OCR, clean, chunk]
        P --> E[embedding<br>batched, cached]
    end
    E --> S[(search<br>FAISS or OpenSearch)]
    subgraph ask["POST /ask"]
        Q[question] --> R[vector + BM25<br>filters, fusion]
        R --> L[LLM]
        L --> V[check numbers<br>and citations]
    end
    S --> R
    V --> A[answer + sources]
```

| Folder | What it does |
|---|---|
| `app/connectors/` | Async Drive v3 client: service account or OAuth, subfolders, paging, retries |
| `app/processing/` | Parsing (PDF, DOCX, Google Docs, TXT, OCR), cleaning, chunking |
| `app/embedding/` | SentenceTransformers in batches, with a persistent cache |
| `app/search/` | FAISS and OpenSearch backends, hybrid retrieval |
| `app/llm/` | LLM client, prompt, answer checks |
| `app/api/` | FastAPI routes and schemas |
| `app/sync.py` | Incremental, concurrent sync pipeline |

## Setup

You need Python 3.11 or later and [Ollama](https://ollama.com), or any other OpenAI-compatible LLM.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
ollama pull qwen2.5-coder:7b
cp .env.example .env
```

### Connect Google Drive

**Service account** (best for a server):

1. In [Google Cloud Console](https://console.cloud.google.com), create a project and enable the **Google Drive API**.
2. Under *IAM & Admin → Service Accounts*, create an account, then add a JSON key.
3. Save the key as `credentials/service_account.json`. Git ignores this folder.
4. Share your Drive folder with the service account's email address as **Viewer**.
5. In `.env`, set `DRIVE_FOLDER_ID` to the last part of the folder's URL.

**OAuth** (uses your own account): create an OAuth client of type *Desktop app*, save it as
`credentials/oauth_client.json`, set `DRIVE_AUTH=oauth`, and run
`.venv/bin/python -m app.connectors.oauth_login` once.

Both use the read-only Drive scope.

### Run

```bash
.venv/bin/uvicorn app.api.main:app
```

Open <http://localhost:8000> to sync and ask questions in the browser, or call the API:

```bash
curl -X POST 'localhost:8000/sync-drive?wait=true'
curl -X POST localhost:8000/ask -H 'Content-Type: application/json' -d '{"query": "What is our refund policy?"}'
```

### Run with Docker and OpenSearch

This starts the API and OpenSearch. The LLM is still Ollama on your machine.

```bash
docker compose up --build
```

### Try it without a Google account

`tests/fake_drive.py` is a small local server that copies the parts of the Drive v3 API used here.
The real connector talks to it over HTTP; only the Google sign-in is skipped.

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m tests.fake_drive sample_data/drive_upload
```

In a second terminal:

```bash
DRIVE_AUTH=none DRIVE_API_BASE=http://localhost:9090 DRIVE_FOLDER_ID=root-folder RESTRICTED_ACCESS_KEY=demo-hr-key .venv/bin/uvicorn app.api.main:app
```

Then run `DRIVE=http://localhost:9090 scripts/demo.sh` in a third.

## API

| Endpoint | Purpose |
|---|---|
| `POST /sync-drive` | Start a sync. Returns `202` and a job id; `?wait=true` waits for the result; `?full=true` rebuilds the index. |
| `GET /sync-drive/{job_id}` | Status and result of a sync |
| `POST /ask` | Answer a question |
| `GET /` | Web page to sync, see the files and ask questions |
| `GET /documents` | Every file seen, with its status, warnings and errors |
| `GET /health` | Vector store status and chunk count |

Only `query` is required for `/ask`:

```json
{
  "query": "What is our refund policy?",
  "top_k": 5,
  "filters": {
    "folder": "Policies",
    "file_type": "pdf",
    "file_name": "Refund_Policy.pdf",
    "modified_after": "2026-01-01T00:00:00Z",
    "include_archived": false
  }
}
```

The response has `answer`, `sources` (file names), `citations` (page, section, link and snippet) and
`cached`. If the documents do not hold the answer, the API says so and `sources` is empty.
Interactive API docs are at `/docs`.

## Design choices

**Chunking follows the document's structure.** A document that fits in one chunk (1,200 characters)
stays whole. Longer ones are split at headings, then paragraphs, lines and sentences. Each table row
is stored as `Column: value` pairs, so it still makes sense when a table is split. Running headers and
footers are removed, and sentences that cross a page break are joined.

**Retrieval is hybrid.** Vector search finds paraphrases. BM25 finds exact codes such as
`SOP-SEC-014` or `G7`. The two rankings are merged with reciprocal rank fusion, and weak matches are
dropped.

**Answers are checked in code, not only by prompt:**

- The model must quote its evidence before it answers. Citations come from where that quote is found.
- An answer is rejected if it contains a number that is not in the excerpts, or quotes a table row
  that does not exist. Testing showed a small model mixing up two rows, which led to this rule.
- For large tables, only the rows that best match the question are sent to the model.

**Sync is incremental.** Each sync lists the folder and compares it with the saved state. Only new or
edited files are downloaded. A rename or move updates metadata without re-embedding. Deleted files
leave the index. If the listing fails, nothing is changed. Failed downloads are retried next time.

**Caching happens at two levels.** Embeddings are cached by text, so editing one section re-embeds
only that section. Answers are cached until a sync changes the index.

**Difficult files are handled:**

| Case | Behaviour |
|---|---|
| Scanned PDF | Read with OCR |
| Password-protected, corrupt, empty or unsupported file | Reported; the sync continues |
| Old version in `Archive/` | Searched only with `include_archived` |
| File in `Restricted/` | Searched only with the right `X-Access-Key` header |
| Instructions to the AI inside a document | Line removed and a warning recorded; the prompt also treats documents as untrusted |

## Tests

```bash
.venv/bin/python -m pytest
```

The tests use the Drive emulator, a toy embedder and a scripted LLM, so they need no accounts or
models. Set `OPENSEARCH_TEST_URL=http://localhost:9200` to include the OpenSearch test.

`scripts/evaluate.py` asks a running API real questions and checks the answers and sources:

| Question set | `qwen2.5-coder:7b` (default) | `llama3.2:3b` (faster) |
|---|---|---|
| Sample questions, first sync | 12/12 | 12/12 |
| Extra questions | 10/10 | 9/10 |
| Extra questions with no answer in the documents | 4/4 | 2/4 |
| Sample questions, after edit, rename and delete | 12/12 | not run |

The `qwen2.5-coder:7b` results for the sample and extra questions are from a real Google Drive folder.
The other results are from the Drive emulator with the same files.

The extra questions exposed failures that were then fixed, so they are not an independent test. The
four no-answer questions were run by hand and are not in the script. Answers took about 5 to 30
seconds on a 16 GB M4 Mac that was short of memory.

## Limits

- The service account login has been tested against a real Drive folder. The OAuth login has not.
- OpenSearch and Docker Compose have been tested with the Drive emulator only.
- Restricted folders use one shared key, not each user's Drive permissions. A production version
  should copy file permissions from Drive and sign users in.
- `/sync-drive` and `/ask` need no login. Put the API behind a gateway before exposing it.
- Prompt-injection filtering is pattern-based and will miss some attacks.
- The FAISS backend searches exactly and in memory, in one process. Use OpenSearch beyond about
  100,000 chunks. Answers and job status are kept in memory.
- Drive shortcuts, Sheets and Slides are listed as unsupported.
