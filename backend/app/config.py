import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
# Sur Vercel, seul /tmp est inscriptible et il est éphémère : y définir TURSO_DATABASE_URL
# (voir README, « Déploiement »). Ce fichier temporaire ne sert qu'en l'absence de Turso.
DEFAULT_DB_PATH = (
    Path("/tmp/app.db") if os.environ.get("VERCEL") else BACKEND_DIR / "data" / "app.db"
)


class Settings(BaseSettings):
    """Configuration du backend, surchargeable via backend/.env (jamais commite)."""

    model_config = SettingsConfigDict(
        env_file=BACKEND_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,
    )

    llm_base_url: str = "https://api.groq.com/openai/v1"
    llm_api_key: str = ""
    llm_model: str = "openai/gpt-oss-20b"

    database_path: Path = DEFAULT_DB_PATH
    # Base Turso (SQLite hébergé) : si l'URL est définie, elle remplace database_path.
    turso_database_url: str = ""
    turso_auth_token: str = ""
    # Mettre COOKIE_SECURE=true derrière HTTPS.
    cookie_secure: bool = False

    # Embeddings locaux via Ollama (confidentialité : le texte reste sur la machine).
    embedding_base_url: str = "http://localhost:11434"
    embedding_model: str = "nomic-embed-text"
    embedding_dim: int = 768
    embedding_timeout: float = 30.0
    embedding_batch_size: int = 32

    # Découpage et recherche vectorielle.
    chunk_budget_tokens: int = 500
    retrieval_top_k: int = 5
    retrieval_min_score: float = 0.0
    vector_store: Literal["sqlite", "postgres"] = "sqlite"
    # DSN PostgreSQL utilisé quand VECTOR_STORE=postgres (colonne pgvector).
    database_url: str = ""

    # RAG dans /api/explain : passages pertinents plutôt que le document entier.
    rag_enabled: bool = True
    rag_top_k: int = 5
    rag_min_score: float = 0.0
    rag_max_context_chars: int = 12_000
    rag_fallback_full_document: bool = True


@lru_cache
def get_settings() -> Settings:
    return Settings()
