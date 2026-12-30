"""All settings come from environment variables or .env (see .env.example)."""
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Google Drive
    drive_folder_id: str = ""
    drive_auth: Literal["service_account", "oauth", "none"] = "service_account"
    google_service_account_file: Path = Path("credentials/service_account.json")
    google_oauth_client_file: Path = Path("credentials/oauth_client.json")
    google_oauth_token_file: Path = Path("credentials/oauth.token.json")
    drive_api_base: str = "https://www.googleapis.com/drive/v3"
    sync_concurrency: int = 4
    max_file_mb: int = 50

    # Folder rules (matched against any folder name in the file's path)
    archive_folders: str = "Archive"
    restricted_folders: str = "Restricted"
    restricted_access_key: str = ""  # empty = nobody can query restricted files

    # Processing
    chunk_chars: int = 1200
    chunk_overlap_chars: int = 150
    ocr_enabled: bool = True

    # Embedding
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_batch_size: int = 32

    # Storage
    data_dir: Path = Path("data")
    vector_backend: Literal["faiss", "opensearch"] = "faiss"
    opensearch_url: str = "http://localhost:9200"
    opensearch_index: str = "drive-chunks"

    # LLM: any OpenAI-compatible endpoint (Ollama by default)
    llm_base_url: str = "http://localhost:11434/v1"
    llm_api_key: str = "ollama"
    llm_model: str = "qwen2.5-coder:7b"
    llm_timeout_s: float = 120

    # Query
    top_k: int = 5
    similarity_margin: float = 0.1  # drop excerpts this far below the best match
    max_context_chars: int = 7000  # about 2,800 tokens; fits Ollama's 4096-token default
    answer_cache_size: int = 256
    answer_cache_ttl_s: int = 3600

    @staticmethod
    def _names(value: str) -> set[str]:
        return {v.strip().lower() for v in value.split(",") if v.strip()}

    def is_archived(self, folders: list[str]) -> bool:
        return bool(self._names(self.archive_folders) & {f.lower() for f in folders})

    def is_restricted(self, folders: list[str]) -> bool:
        return bool(self._names(self.restricted_folders) & {f.lower() for f in folders})


@lru_cache
def get_settings() -> Settings:
    return Settings()
