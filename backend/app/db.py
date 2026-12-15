"""Accès à la base, sans ORM.

- En local : fichier SQLite (bibliothèque standard `sqlite3`).
- En production : Turso (SQLite hébergé), dès que TURSO_DATABASE_URL est défini.
Les deux exposent la même interface (`execute`, `fetchone`, `row["col"]`...) et
le même SQL : les routes n'ont pas à savoir laquelle elles utilisent.
"""

import sqlite3
from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends

from app.config import Settings, get_settings
from app.turso import TursoConnection

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS explanations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    clause TEXT NOT NULL,
    en_clair TEXT NOT NULL,
    a_retenir TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS llm_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    model TEXT NOT NULL,
    request TEXT NOT NULL,
    response TEXT,
    error TEXT,
    duration_ms INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    size INTEGER NOT NULL,
    pages INTEGER NOT NULL,
    text TEXT NOT NULL,
    content BLOB NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    chunk_index INTEGER NOT NULL,
    page_start INTEGER NOT NULL,
    page_end INTEGER NOT NULL,
    text TEXT NOT NULL,
    embedding BLOB NOT NULL,
    embedding_dim INTEGER NOT NULL,
    model TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(document_id, chunk_index)
);
CREATE INDEX IF NOT EXISTS idx_llm_logs_user ON llm_logs(user_id, id);
CREATE INDEX IF NOT EXISTS idx_documents_user ON documents(user_id, id);
CREATE INDEX IF NOT EXISTS idx_explanations_user ON explanations(user_id, id);
CREATE INDEX IF NOT EXISTS idx_chunks_document ON chunks(document_id);
CREATE INDEX IF NOT EXISTS idx_chunks_user ON chunks(user_id, document_id);
"""

Connection = sqlite3.Connection | TursoConnection

# Bases Turso dont le schéma a déjà été créé par ce processus (un aller-retour réseau
# de moins par requête).
_turso_ready: set[str] = set()


def _sqlite(settings: Settings) -> Iterator[sqlite3.Connection]:
    settings.database_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.database_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _turso(settings: Settings) -> Iterator[TursoConnection]:
    conn = TursoConnection(settings.turso_database_url, settings.turso_auth_token)
    if settings.turso_database_url not in _turso_ready:
        conn.executescript(SCHEMA)
        _turso_ready.add(settings.turso_database_url)
    yield conn


def get_db(settings: Annotated[Settings, Depends(get_settings)]) -> Iterator[Connection]:
    """Une connexion par requête ; crée les tables au besoin."""
    if settings.turso_database_url:
        yield from _turso(settings)
    else:
        yield from _sqlite(settings)


Db = Annotated[Connection, Depends(get_db)]
