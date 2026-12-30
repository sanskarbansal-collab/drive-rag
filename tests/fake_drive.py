"""A local stand-in for the parts of the Google Drive v3 API the connector uses.

It serves a folder on disk over HTTP, so the real connector code (listing,
paging, download, Google Docs export) can be tested without a Google account.
As sample_data/README.txt asks, the two policy .docx files act as Google Docs.

    python -m tests.fake_drive sample_data/drive_upload     # port 9090
"""
import hashlib
import sys
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Request, Response

from app.connectors.google_drive import DOCX, FOLDER, GOOGLE_DOC

MIME = {".pdf": "application/pdf", ".txt": "text/plain", ".png": "image/png", ".docx": DOCX}
AS_GOOGLE_DOC = {"Compliance_Policy.docx", "Leave_Policy.docx"}


class FakeDrive:
    def __init__(self, root: Path, page_size: int = 3):
        self.page_size = page_size  # small, so that paging is always exercised
        self.items: dict[str, dict] = {}
        self.calls: list[str] = []
        self.fail_next: list[int] = []  # status codes for the next requests
        self.broken: set[str] = set()  # ids whose download always fails
        self._clock = 0
        self.root = self._add("root", FOLDER, None)
        ids = {root: self.root}
        for p in sorted(root.rglob("*")):
            if p.name.startswith("."):
                continue
            if p.is_dir():
                ids[p] = self._add(p.name, FOLDER, ids[p.parent])
            elif p.name in AS_GOOGLE_DOC:
                self._add(p.stem, GOOGLE_DOC, ids[p.parent], p.read_bytes())
            else:
                self._add(p.name, MIME[p.suffix], ids[p.parent], p.read_bytes())

    def _now(self) -> str:
        self._clock += 1
        return f"2026-12-{1 + self._clock // 1440:02d}T{self._clock // 60 % 24:02d}:{self._clock % 60:02d}:00.000Z"

    def _add(self, name, mime, parent, data=b"") -> str:
        doc_id = "root-folder" if parent is None else "f" + hashlib.md5(f"{parent}/{name}".encode()).hexdigest()[:12]
        self.items[doc_id] = {"id": doc_id, "name": name, "mimeType": mime, "parent": parent,
                              "data": data, "modifiedTime": self._now(), "trashed": False}
        return doc_id

    def add(self, name: str, data: bytes, folder: str) -> str:
        return self._add(name, MIME[Path(name).suffix], self.id(folder), data)

    def id(self, name: str) -> str:
        return next(i for i, x in self.items.items() if x["name"] == name and not x["trashed"])

    def edit(self, name: str, data: bytes):
        self.items[self.id(name)].update(data=data, modifiedTime=self._now())

    def rename(self, name: str, new: str):
        self.items[self.id(name)]["name"] = new

    def move(self, name: str, folder: str):
        self.items[self.id(name)]["parent"] = self.id(folder)

    def trash(self, name: str):
        self.items[self.id(name)]["trashed"] = True

    def public(self, x: dict) -> dict:
        out = {k: x[k] for k in ("id", "name", "mimeType", "modifiedTime", "trashed")}
        if not x["mimeType"].startswith("application/vnd.google-apps"):
            out |= {"md5Checksum": hashlib.md5(x["data"]).hexdigest(), "size": str(len(x["data"]))}
        return out


def create_fake_drive_app(drive: FakeDrive) -> FastAPI:
    app = FastAPI()

    def start(call: str):
        drive.calls.append(call)
        if drive.fail_next:
            raise HTTPException(drive.fail_next.pop(0), "injected failure")

    def item(file_id: str) -> dict:
        if file_id not in drive.items:
            raise HTTPException(404, "File not found")
        return drive.items[file_id]

    @app.get("/files")
    def list_files(q: str, pageToken: str = "0"):
        start("list")
        parent = q.split("'")[1]
        children = [drive.public(x) for x in drive.items.values()
                    if x["parent"] == parent and not x["trashed"]]
        begin, end = int(pageToken), int(pageToken) + drive.page_size
        return {"files": children[begin:end]} | ({"nextPageToken": str(end)} if end < len(children) else {})

    @app.get("/files/{file_id}")
    def get_file(file_id: str, alt: str = ""):
        start("download" if alt == "media" else "metadata")
        x = item(file_id)
        if alt != "media":
            return drive.public(x)
        if x["mimeType"].startswith("application/vnd.google-apps"):
            raise HTTPException(403, "fileNotDownloadable: use export")
        if file_id in drive.broken:
            raise HTTPException(404, "injected permanent failure")
        return Response(x["data"], media_type=x["mimeType"])

    @app.get("/files/{file_id}/export")
    def export(file_id: str, mimeType: str):
        start("export")
        x = item(file_id)
        if x["mimeType"] != GOOGLE_DOC or mimeType != DOCX:
            raise HTTPException(403, "fileNotExportable")
        return Response(x["data"], media_type=mimeType)

    # What a person would do in the Drive web page.
    @app.post("/_test/edit/{name}")
    async def edit(name: str, request: Request):
        drive.edit(name, await request.body())

    @app.post("/_test/rename/{name}")
    def rename(name: str, new_name: str = Body(embed=True)):
        drive.rename(name, new_name)

    @app.post("/_test/trash/{name}")
    def trash(name: str):
        drive.trash(name)

    return app


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(create_fake_drive_app(FakeDrive(Path(sys.argv[1]))), host="127.0.0.1", port=9090,
                log_level="warning")
