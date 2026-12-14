"""D├®coupage, stockage vectoriel (SQLite ou PostgreSQL/pgvector) et s├®lection des passages.

La similarit├® est calcul├®e sur des vecteurs normalis├®s (cosinus = produit scalaire).
Les adapters exposent la m├¬me interface `VectorStore` : la logique m├®tier est partag├®e.
"""

from __future__ import annotations

import math
import re
import sqlite3
from dataclasses import dataclass, replace
from typing import Protocol

from app.config import Settings
from app.services.embeddings import Embedder, cosine_similarity, from_blob, normalize, to_blob

CHARS_PER_TOKEN = 3.2
ARTICLE_RE = re.compile(r"^\s*article\s+\d+", re.IGNORECASE)
CLAUSE_REF_RE = re.compile(r"(?:article|clause)\s+n?┬░?\s*(\d+[a-z]?)", re.IGNORECASE)


@dataclass(frozen=True)
class Chunk:
    index: int
    page_start: int
    page_end: int
    text: str


@dataclass(frozen=True)
class Passage:
    chunk_index: int
    page_start: int
    page_end: int
    text: str
    score: float


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def _split_sections(pages: list[str]) -> list[tuple[int, str]]:
    sections: list[tuple[int, str]] = []
    for number, text in enumerate(pages, start=1):
        current: list[str] = []
        for line in text.splitlines():
            if ARTICLE_RE.match(line) and current:
                sections.append((number, "\n".join(current)))
                current = []
            current.append(line)
        if current:
            sections.append((number, "\n".join(current)))
    return [(number, text) for number, text in sections if text.strip()]


def _split_long(text: str, budget: int) -> list[str]:
    max_chars = max(1, int(budget * CHARS_PER_TOKEN))
    lines: list[str] = []
    for line in text.splitlines():
        lines.extend(line[i : i + max_chars] for i in range(0, max(len(line), 1), max_chars))
    pieces: list[str] = []
    current: list[str] = []
    for line in lines:
        if current and estimate_tokens("\n".join([*current, line])) > budget:
            pieces.append("\n".join(current))
            current = []
        current.append(line)
    if current:
        pieces.append("\n".join(current))
    return pieces


def chunk_pages(pages: list[str], budget_tokens: int) -> list[Chunk]:
    """Blocs d'au plus `budget_tokens` estim├®s, coup├®s sur les titres d'articles."""
    if budget_tokens < 1:
        raise ValueError("Le budget de tokens doit ├¬tre positif.")
    pieces: list[tuple[int, str]] = []
    for number, text in _split_sections(pages):
        if estimate_tokens(text) <= budget_tokens:
            pieces.append((number, text))
        else:
            pieces.extend((number, piece) for piece in _split_long(text, budget_tokens))

    chunks: list[Chunk] = []
    current: list[tuple[int, str]] = []

    def flush() -> None:
        if not current:
            return
        chunks.append(
            Chunk(
                index=len(chunks) + 1,
                page_start=current[0][0],
                page_end=current[-1][0],
                text="\n".join(piece for _, piece in current),
            )
        )
        current.clear()

    for number, text in pieces:
        candidate = "\n".join([*(piece for _, piece in current), text])
        if current and estimate_tokens(candidate) > budget_tokens:
            flush()
        current.append((number, text))
    flush()
    return chunks


def clause_keywords(question: str) -> list[str]:
    """R├®f├®rences ┬½ article 3 ┬╗ / ┬½ clause 3 ┬╗ pour compl├®ter la recherche s├®mantique."""
    keywords: list[str] = []
    for match in CLAUSE_REF_RE.finditer(question):
        number = match.group(1).casefold()
        keywords.extend([f"article {number}", f"clause {number}"])
    return list(dict.fromkeys(keywords))


class VectorStore(Protocol):
    def replace_document_chunks(
        self,
        *,
        user_id: int,
        document_id: int,
        chunks: list[Chunk],
        vectors: list[list[float]],
    ) -> None: ...

    def has_chunks(self, *, user_id: int, document_id: int) -> bool: ...

    def search(
        self,
        *,
        user_id: int,
        document_id: int,
        query_vector: list[float],
        top_k: int,
        min_score: float,
    ) -> list[Passage]: ...

    def search_lexical(
        self, *, user_id: int, document_id: int, keywords: list[str], limit: int
    ) -> list[Passage]: ...


class SQLiteVectorStore:
    """Vecteurs en BLOB float32 ; cosinus brute-force c├┤t├® Python (petits corpus)."""

    def __init__(self, db: sqlite3.Connection, model: str, dimension: int) -> None:
        self.db = db
        self.model = model
        self.dimension = dimension

    def replace_document_chunks(
        self,
        *,
        user_id: int,
        document_id: int,
        chunks: list[Chunk],
        vectors: list[list[float]],
    ) -> None:
        if len(chunks) != len(vectors):
            raise ValueError("Il faut un vecteur par bloc.")
        self.db.execute(
            "DELETE FROM chunks WHERE document_id = ? AND user_id = ?",
            (document_id, user_id),
        )
        self.db.executemany(
            "INSERT INTO chunks (user_id, document_id, chunk_index, page_start, page_end,"
            " text, embedding, embedding_dim, model) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    user_id,
                    document_id,
                    chunk.index,
                    chunk.page_start,
                    chunk.page_end,
                    chunk.text,
                    to_blob(vector),
                    self.dimension,
                    self.model,
                )
                for chunk, vector in zip(chunks, vectors, strict=True)
            ],
        )

    def has_chunks(self, *, user_id: int, document_id: int) -> bool:
        row = self.db.execute(
            "SELECT 1 FROM chunks WHERE document_id = ? AND user_id = ? AND model = ?"
            " AND embedding_dim = ? LIMIT 1",
            (document_id, user_id, self.model, self.dimension),
        ).fetchone()
        return row is not None

    def _rows(self, user_id: int, document_id: int):
        return self.db.execute(
            "SELECT chunk_index, page_start, page_end, text, embedding FROM chunks"
            " WHERE document_id = ? AND user_id = ? AND model = ? AND embedding_dim = ?",
            (document_id, user_id, self.model, self.dimension),
        ).fetchall()

    def search(
        self,
        *,
        user_id: int,
        document_id: int,
        query_vector: list[float],
        top_k: int,
        min_score: float,
    ) -> list[Passage]:
        passages: list[Passage] = []
        for row in self._rows(user_id, document_id):
            score = cosine_similarity(query_vector, from_blob(row["embedding"]))
            if score >= min_score:
                passages.append(
                    Passage(
                        chunk_index=row["chunk_index"],
                        page_start=row["page_start"],
                        page_end=row["page_end"],
                        text=row["text"],
                        score=score,
                    )
                )
        passages.sort(key=lambda passage: passage.score, reverse=True)
        return passages[:top_k]

    def search_lexical(
        self, *, user_id: int, document_id: int, keywords: list[str], limit: int
    ) -> list[Passage]:
        if not keywords:
            return []
        conditions = " OR ".join("text LIKE ?" for _ in keywords)
        params = [
            document_id,
            user_id,
            self.model,
            self.dimension,
            *(f"%{keyword}%" for keyword in keywords),
            limit,
        ]
        rows = self.db.execute(
            "SELECT chunk_index, page_start, page_end, text FROM chunks"
            " WHERE document_id = ? AND user_id = ? AND model = ? AND embedding_dim = ?"
            f" AND ({conditions}) LIMIT ?",
            params,
        ).fetchall()
        return [
            Passage(
                chunk_index=row["chunk_index"],
                page_start=row["page_start"],
                page_end=row["page_end"],
                text=row["text"],
                score=1.0,
            )
            for row in rows
        ]


_pg_initialized: set[tuple[str, int]] = set()


def vector_literal(vector: list[float]) -> str:
    return "[" + ",".join(f"{value:.7f}" for value in vector) + "]"


class PgVectorStore:
    """Vecteurs dans PostgreSQL avec l'extension pgvector (import de psycopg paresseux)."""

    def __init__(self, dsn: str, model: str, dimension: int) -> None:
        if not dsn:
            raise ValueError("DATABASE_URL est requis pour VECTOR_STORE=postgres.")
        self.dsn = dsn
        self.model = model
        self.dimension = dimension
        key = (dsn, dimension)
        if key not in _pg_initialized:
            self._init_schema()
            _pg_initialized.add(key)

    def _connect(self):
        import psycopg

        return psycopg.connect(self.dsn)

    def _init_schema(self) -> None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
            cur.execute(
                "CREATE TABLE IF NOT EXISTS chunks ("
                " id BIGSERIAL PRIMARY KEY,"
                " document_id BIGINT NOT NULL,"
                " user_id BIGINT NOT NULL,"
                " chunk_index INTEGER NOT NULL,"
                " page_start INTEGER NOT NULL,"
                " page_end INTEGER NOT NULL,"
                " text TEXT NOT NULL,"
                f" embedding vector({int(self.dimension)}) NOT NULL,"
                " model TEXT NOT NULL,"
                " created_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
                " UNIQUE(document_id, chunk_index))"
            )
        try:
            with self._connect() as conn, conn.cursor() as cur:
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_chunks_embedding"
                    " ON chunks USING hnsw (embedding vector_cosine_ops)"
                )
        except Exception:
            pass

    def replace_document_chunks(
        self,
        *,
        user_id: int,
        document_id: int,
        chunks: list[Chunk],
        vectors: list[list[float]],
    ) -> None:
        if len(chunks) != len(vectors):
            raise ValueError("Il faut un vecteur par bloc.")
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "DELETE FROM chunks WHERE document_id = %s AND user_id = %s",
                (document_id, user_id),
            )
            cur.executemany(
                "INSERT INTO chunks (document_id, user_id, chunk_index, page_start, page_end,"
                " text, embedding, model) VALUES (%s, %s, %s, %s, %s, %s, %s::vector, %s)",
                [
                    (
                        document_id,
                        user_id,
                        chunk.index,
                        chunk.page_start,
                        chunk.page_end,
                        chunk.text,
                        vector_literal(vector),
                        self.model,
                    )
                    for chunk, vector in zip(chunks, vectors, strict=True)
                ],
            )

    def has_chunks(self, *, user_id: int, document_id: int) -> bool:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM chunks WHERE document_id = %s AND user_id = %s AND model = %s"
                " LIMIT 1",
                (document_id, user_id, self.model),
            )
            return cur.fetchone() is not None

    def search(
        self,
        *,
        user_id: int,
        document_id: int,
        query_vector: list[float],
        top_k: int,
        min_score: float,
    ) -> list[Passage]:
        literal = vector_literal(query_vector)
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT chunk_index, page_start, page_end, text, score FROM ("
                " SELECT chunk_index, page_start, page_end, text,"
                " 1 - (embedding <=> %s::vector) AS score FROM chunks"
                " WHERE document_id = %s AND user_id = %s AND model = %s"
                ") ranked WHERE score >= %s ORDER BY score DESC LIMIT %s",
                (literal, document_id, user_id, self.model, min_score, top_k),
            )
            return [
                Passage(
                    chunk_index=row[0],
                    page_start=row[1],
                    page_end=row[2],
                    text=row[3],
                    score=float(row[4]),
                )
                for row in cur.fetchall()
            ]

    def search_lexical(
        self, *, user_id: int, document_id: int, keywords: list[str], limit: int
    ) -> list[Passage]:
        if not keywords:
            return []
        conditions = " OR ".join("text ILIKE %s" for _ in keywords)
        params = [
            document_id,
            user_id,
            self.model,
            *(f"%{keyword}%" for keyword in keywords),
            limit,
        ]
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT chunk_index, page_start, page_end, text FROM chunks"
                " WHERE document_id = %s AND user_id = %s AND model = %s"
                f" AND ({conditions}) LIMIT %s",
                params,
            )
            return [
                Passage(
                    chunk_index=row[0],
                    page_start=row[1],
                    page_end=row[2],
                    text=row[3],
                    score=1.0,
                )
                for row in cur.fetchall()
            ]


def build_vector_store(settings: Settings, db: sqlite3.Connection) -> VectorStore:
    if settings.vector_store == "postgres":
        return PgVectorStore(
            settings.database_url, settings.embedding_model, settings.embedding_dim
        )
    return SQLiteVectorStore(db, settings.embedding_model, settings.embedding_dim)


def merge_passages(*groups: list[Passage], top_k: int) -> list[Passage]:
    merged: dict[int, Passage] = {}
    for group in groups:
        for passage in group:
            known = merged.get(passage.chunk_index)
            if known is None or passage.score > known.score:
                merged[passage.chunk_index] = passage
    ordered = sorted(merged.values(), key=lambda passage: passage.score, reverse=True)
    return ordered[:top_k]


def select_relevant(passages: list[Passage], max_chars: int) -> list[Passage]:
    """Garde les passages les mieux not├®s, dans l'ordre du document, sous le budget."""
    if max_chars <= 0:
        return []
    selected: list[Passage] = []
    total = 0
    for passage in sorted(passages, key=lambda item: item.score, reverse=True):
        separator = 5 if selected else 0
        remaining = max_chars - total - separator
        if remaining <= 0:
            break
        if len(passage.text) + separator > max_chars - total:
            if remaining > 40:
                text = passage.text[:remaining].rstrip() + "ÔÇª"
                selected.append(replace(passage, text=text))
            break
        selected.append(passage)
        total += len(passage.text) + separator
    selected.sort(key=lambda passage: (passage.page_start, passage.chunk_index))
    return selected


def format_context(passages: list[Passage], max_chars: int) -> str:
    selected = select_relevant(passages, max_chars)
    if not selected:
        return ""
    blocks = [f"[pages {item.page_start}-{item.page_end}]\n{item.text}" for item in selected]
    return "\n---\n".join(blocks)


class RetrievalService:
    def __init__(self, embedder: Embedder, store: VectorStore) -> None:
        self.embedder = embedder
        self.store = store

    async def index_document(
        self,
        *,
        user_id: int,
        document_id: int,
        pages: list[str],
        budget_tokens: int,
    ) -> int:
        chunks = chunk_pages(pages, budget_tokens)
        if not chunks:
            return 0
        vectors = await self.embedder.embed([chunk.text for chunk in chunks])
        normalized = [normalize(vector) for vector in vectors]
        self.store.replace_document_chunks(
            user_id=user_id,
            document_id=document_id,
            chunks=chunks,
            vectors=normalized,
        )
        return len(chunks)

    async def ensure_indexed(
        self,
        *,
        user_id: int,
        document_id: int,
        pages: list[str],
        budget_tokens: int,
    ) -> None:
        if not self.store.has_chunks(user_id=user_id, document_id=document_id):
            await self.index_document(
                user_id=user_id,
                document_id=document_id,
                pages=pages,
                budget_tokens=budget_tokens,
            )

    async def retrieve(
        self,
        *,
        user_id: int,
        document_id: int,
        query: str,
        top_k: int,
        min_score: float,
    ) -> list[Passage]:
        vector = normalize((await self.embedder.embed([query]))[0])
        return self.store.search(
            user_id=user_id,
            document_id=document_id,
            query_vector=vector,
            top_k=top_k,
            min_score=min_score,
        )

    async def retrieve_for_question(
        self,
        *,
        user_id: int,
        document_id: int,
        question: str,
        top_k: int,
        min_score: float,
    ) -> list[Passage]:
        semantic = await self.retrieve(
            user_id=user_id,
            document_id=document_id,
            query=question,
            top_k=max(top_k * 2, top_k),
            min_score=min_score,
        )
        lexical = self.store.search_lexical(
            user_id=user_id,
            document_id=document_id,
            keywords=clause_keywords(question),
            limit=top_k,
        )
        return merge_passages(lexical, semantic, top_k=top_k)
