#!/usr/bin/env bash
# Terminal demo of the whole system. Needs the API on :8000 and the local Drive
# emulator on :9090 (see README, "Try it without a Google account").
set -euo pipefail
API=${API:-http://localhost:8000}
DRIVE=${DRIVE:-http://localhost:9090}
HR_KEY=${RESTRICTED_ACCESS_KEY:-demo-hr-key}
cd "$(dirname "$0")/.."

say()  { printf '\n\033[1;36m# %s\033[0m\n' "$*"; sleep "${PAUSE:-2}"; }
show() { printf '\033[1;32m$\033[0m %s\n' "$*"; sleep 0.6; }
sync_drive() {
  show "curl -X POST '$API/sync-drive?wait=true'"
  curl -s -X POST "$API/sync-drive?wait=true" | python3 -c '
import json, sys
r = json.load(sys.stdin)["result"]
for k in ("added", "updated", "metadata_only", "deleted"):
    if r[k]: print("  %s (%d): %s" % (k, len(r[k]), ", ".join(r[k])))
for k in ("skipped", "failed"):
    for f in r[k]: print("  %s: %s - %s" % (k, f["file"], f["reason"]))
print("  unchanged: %(unchanged)d   chunks written: %(chunks_written)d   seconds: %(seconds)s" % r)'
  sleep "${PAUSE:-2}"
}
ask() {  # question [extra JSON fields] [access key]
  local body="{\"query\": \"$1\"${2:+, $2}}"
  show "curl -X POST $API/ask -d '$body'${3:+ -H 'X-Access-Key: ***'}"
  curl -s -X POST "$API/ask" -H 'Content-Type: application/json' ${3:+-H "X-Access-Key: $3"} -d "$body" |
    python3 -c '
import json, sys
r = json.load(sys.stdin)
print(json.dumps({k: r[k] for k in ("answer", "sources", "cached")}, indent=2, ensure_ascii=False))'
  sleep "${PAUSE:-2}"
}

say "Drive RAG: ask questions about documents in Google Drive"
say "This recording uses a local emulator of the Drive v3 API, not a real Google account."
say "1. First sync: PDF, Google Docs and TXT files, including a scan (OCR) and broken files"
sync_drive
say "2. Questions, answered from the documents with sources"
ask "What is our refund policy?"
ask "What are our company policies on compliance?"
say "One row of a 36-row table"
ask "What is the hotel limit for grade G7 in a Tier 2 city?"
say "From a scanned PDF, read with OCR"
ask "What are the payment terms with Kaveri Logistics?"
say "3. The same question again is served from the cache"
ask "What is our refund policy?"
say "4. Not in the documents: it says so instead of guessing"
ask "What is our stock option policy?"
say "5. Restricted folder: hidden without the access key"
ask "What is the salary of the Chief Executive?"
ask "What is the salary of the Chief Executive?" "" "$HR_KEY"
say "6. Metadata filters: search an archived policy on request"
ask "What was the refund window?" '"filters": {"file_name": "Refund_Policy_2024.pdf", "include_archived": true}'
say "7. Change files in Drive: edit the refund policy, rename the SOP, delete the leave policy"
curl -sf -X POST "$DRIVE/_test/edit/Refund_Policy.pdf" --data-binary @sample_data/sync_changes/Refund_Policy.pdf >/dev/null
curl -sf -X POST "$DRIVE/_test/rename/IT_Security_SOP.txt" -H 'Content-Type: application/json' -d '{"new_name": "SOP-SEC-014.txt"}' >/dev/null
curl -sf -X POST "$DRIVE/_test/trash/Leave_Policy" >/dev/null
say "Incremental sync: only the changes are processed"
sync_drive
ask "What is our refund policy?"
ask "What should I do if I lose my laptop?"
ask "How many earned leaves does an intern get?"
say "Done. Code, tests and setup steps are in the repository."
