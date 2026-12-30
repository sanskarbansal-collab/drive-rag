import copy
import functools
import hashlib
import re
from pathlib import Path

import httpx
import numpy as np
import pytest

import app.sync
from app.config import Settings
from app.connectors import google_drive
from app.connectors.google_drive import GoogleDriveConnector
from app.embedding.embedder import Embedder
from app.service import RAGService
from tests.fake_drive import FakeDrive, create_fake_drive_app

SAMPLE = Path(__file__).parent.parent / "sample_data"


class HashEmbedder(Embedder):
    """Fast bag-of-words vectors: no model download, but still meaningful overlap."""
    encoded = 0

    def _encode(self, texts):
        self.encoded += len(texts)
        out = np.zeros((len(texts), 256), dtype="float32")
        for i, t in enumerate(texts):
            for w in re.findall(r"\w+", t.lower()):
                out[i, int(hashlib.md5(w.encode()).hexdigest(), 16) % 256] += 1
        return out / np.maximum(np.linalg.norm(out, axis=1, keepdims=True), 1e-9)


class ScriptedLLM:
    """Returns a fixed reply and records what it was asked."""

    def __init__(self):
        self.reply = {"found": True, "answer": "ok", "citations": [1]}
        self.prompts: list[str] = []

    async def complete_json(self, system, user, schema):
        self.prompts.append(user)
        return self.reply


_parse_once = functools.cache(app.sync.parse)


@pytest.fixture(autouse=True)
def reuse_parsed_files(monkeypatch):
    """Parse each distinct file once per test run; OCR on every sync is slow."""
    monkeypatch.setattr(app.sync, "parse", lambda *a: copy.deepcopy(_parse_once(*a)))


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, drive_auth="none", drive_api_base="http://drive",
                    drive_folder_id="root-folder", data_dir=tmp_path, restricted_access_key="hr-key",
                    vector_backend="faiss")


@pytest.fixture
def drive():
    return FakeDrive(SAMPLE / "drive_upload")


@pytest.fixture
def connector(settings, drive, monkeypatch):
    monkeypatch.setattr(google_drive.random, "random", lambda: 0)

    async def no_sleep(_):
        pass
    monkeypatch.setattr(google_drive.asyncio, "sleep", no_sleep)
    transport = httpx.ASGITransport(app=create_fake_drive_app(drive))
    return lambda: GoogleDriveConnector(settings, httpx.AsyncClient(transport=transport))


@pytest.fixture
def service(settings, connector):
    s = RAGService(settings, llm=ScriptedLLM(), connector=connector)
    s.embedder = s.sync.embedder = HashEmbedder(settings, s.state)
    return s
