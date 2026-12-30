"""Async Google Drive v3 connector (read-only)."""
import asyncio
import logging
import random
from collections import deque

import httpx
from google.auth.transport.requests import Request
from google.oauth2 import service_account
from google.oauth2.credentials import Credentials

from app.config import Settings
from app.models import DriveFile

log = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]
FOLDER = "application/vnd.google-apps.folder"
GOOGLE_DOC = "application/vnd.google-apps.document"
PDF = "application/pdf"
TEXT = "text/plain"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

# Drive mime type -> file_type used by the parser and the metadata filter
SUPPORTED = {PDF: "pdf", GOOGLE_DOC: "gdoc", DOCX: "docx", TEXT: "txt"}

FIELDS = "id,name,mimeType,modifiedTime,md5Checksum,size,webViewLink"
RETRY_STATUS = {429, 500, 502, 503, 504}
RATE_LIMIT_REASONS = ("rateLimitExceeded", "userRateLimitExceeded")


class DriveError(RuntimeError):
    pass


def load_credentials(s: Settings):
    if s.drive_auth == "none":
        if "googleapis.com" in s.drive_api_base:
            raise DriveError("DRIVE_AUTH=none only works with a local Drive emulator")
        return None
    if s.drive_auth == "service_account":
        if not s.google_service_account_file.exists():
            raise DriveError(f"Service account key not found: {s.google_service_account_file}")
        return service_account.Credentials.from_service_account_file(
            str(s.google_service_account_file), scopes=SCOPES)
    if not s.google_oauth_token_file.exists():
        raise DriveError("No OAuth token. Run: python -m app.connectors.oauth_login")
    return Credentials.from_authorized_user_file(str(s.google_oauth_token_file), SCOPES)


class GoogleDriveConnector:
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None):
        self.s = settings
        self.creds = load_credentials(settings)
        self.http = client or httpx.AsyncClient(timeout=60, follow_redirects=True)
        self._token_lock = asyncio.Lock()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.http.aclose()

    async def _headers(self) -> dict[str, str]:
        if self.creds is None:
            return {}
        async with self._token_lock:
            if not self.creds.valid:
                await asyncio.to_thread(self.creds.refresh, Request())
        return {"Authorization": f"Bearer {self.creds.token}"}

    async def _get(self, path: str, params: dict, attempts: int = 5) -> httpx.Response:
        """GET with exponential backoff on rate limits, 5xx and network errors."""
        for attempt in range(attempts):
            last = attempt == attempts - 1
            try:
                r = await self.http.get(f"{self.s.drive_api_base}{path}", params=params,
                                        headers=await self._headers())
            except httpx.TransportError as e:
                if last:
                    raise DriveError(f"Drive unreachable: {e!r}") from e
            else:
                if r.is_success:
                    return r
                limited = r.status_code == 403 and any(x in r.text for x in RATE_LIMIT_REASONS)
                if last or not (limited or r.status_code in RETRY_STATUS):
                    raise DriveError(f"Drive API {r.status_code} on {path}: {r.text[:200]}")
            await asyncio.sleep(min(2**attempt * 0.5, 16) + random.random() * 0.25)
        raise AssertionError("unreachable")

    async def _list_folder(self, folder_id: str) -> list[dict]:
        items, token = [], None
        while True:
            params = {
                "q": f"'{folder_id}' in parents and trashed = false",
                "fields": f"nextPageToken,files({FIELDS})",
                "pageSize": 200,
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
            }
            if token:
                params["pageToken"] = token
            data = (await self._get("/files", params)).json()
            items += data.get("files", [])
            token = data.get("nextPageToken")
            if not token:
                return items

    async def list_files(self) -> list[DriveFile]:
        """Every non-folder file below the configured folder.

        Raises if any page fails. A partial listing must never reach the sync
        step, because files missing from it would be treated as deleted.
        """
        root = self.s.drive_folder_id
        if not root:
            raise DriveError("DRIVE_FOLDER_ID is not set")
        # A list query on a missing or unshared folder returns [] rather than an error.
        meta = (await self._get(f"/files/{root}", {
            "fields": "id,mimeType,trashed", "supportsAllDrives": "true"})).json()
        if meta.get("mimeType") != FOLDER or meta.get("trashed"):
            raise DriveError("DRIVE_FOLDER_ID is not an active folder")

        files: dict[str, DriveFile] = {}
        seen, queue = {root}, deque([(root, [])])
        while queue:
            folder_id, folders = queue.popleft()
            for it in await self._list_folder(folder_id):
                if it["mimeType"] == FOLDER:
                    if it["id"] not in seen:
                        seen.add(it["id"])
                        queue.append((it["id"], [*folders, it["name"]]))
                    continue
                files[it["id"]] = DriveFile(
                    doc_id=it["id"], file_name=it["name"], mime_type=it["mimeType"],
                    modified_time=it["modifiedTime"], md5=it.get("md5Checksum"),
                    size=int(it.get("size", 0)), link=it.get("webViewLink"), folders=folders)
        return list(files.values())

    async def download(self, f: DriveFile) -> bytes:
        """File bytes. Google Docs are exported as DOCX, which keeps headings and tables."""
        if f.size > self.s.max_file_mb * 1024 * 1024:
            raise DriveError(f"File is larger than {self.s.max_file_mb} MB")
        if f.mime_type == GOOGLE_DOC:
            r = await self._get(f"/files/{f.doc_id}/export", {"mimeType": DOCX})
        else:
            r = await self._get(f"/files/{f.doc_id}", {"alt": "media", "supportsAllDrives": "true"})
        return r.content
