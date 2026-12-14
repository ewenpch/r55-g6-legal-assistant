import json
import sqlite3
import time
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, field_validator

from app.api.auth import CurrentUser
from app.api.health import get_http_client
from app.api.retrieval import get_retrieval
from app.config import Settings, get_settings
from app.db import Db
from app.services import reperes
from app.services.llm import LLMError, explain_clause
from app.services.retrieval import RetrievalService, format_context

router = APIRouter(prefix="/api", tags=["explain"])

MAX_CHARS = 4000
MAX_DOCUMENT_CHARS = 60_000


def _normalize(text: str) -> str:
    return " ".join(text.split()).casefold()


HISTORY_LIMIT = 20


class ExplainRequest(BaseModel):
    text: str
    document_id: int | None = None

    @field_validator("text")
    @classmethod
    def _check_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Collez une clause ├á expliquer.")
        if len(value) > MAX_CHARS:
            raise ValueError(f"Le texte est trop long ({MAX_CHARS} caract├¿res maximum).")
        return value


class SourceRef(BaseModel):
    page_start: int
    page_end: int
    score: float


class ExplainResponse(BaseModel):
    en_clair: str
    a_retenir: list[str]
    extrait: str = ""
    sources: list[SourceRef] = []


class LogItem(BaseModel):
    id: int
    model: str
    request: str
    response: str | None
    error: str | None
    duration_ms: int
    created_at: str


def _log_call(
    db: sqlite3.Connection,
    user_id: int,
    model: str,
    request: str,
    response: str | None,
    error: str | None,
    started: float,
) -> None:
    """Journal des appels au LLM : demande, r├®ponse, dur├®e, erreur ├®ventuelle (jamais la cl├®)."""
    duration_ms = round((time.perf_counter() - started) * 1000)
    db.execute(
        "INSERT INTO llm_logs (user_id, model, request, response, error, duration_ms)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (user_id, model, request, response, error, duration_ms),
    )
    db.commit()


class HistoryItem(BaseModel):
    en_clair: str
    a_retenir: list[str]
    id: int
    clause: str
    created_at: str


async def _document_context(
    *,
    service: RetrievalService,
    settings: Settings,
    user_id: int,
    document_id: int,
    content: bytes,
    full_text: str,
    question: str,
) -> tuple[str, list[SourceRef], bool]:
    """Passages pertinents via RAG, sinon repli sur le document complet."""
    if settings.rag_enabled and settings.embedding_base_url:
        try:
            pages = reperes.extract_pages(content)
            await service.ensure_indexed(
                user_id=user_id,
                document_id=document_id,
                pages=pages,
                budget_tokens=settings.chunk_budget_tokens,
            )
            passages = await service.retrieve_for_question(
                user_id=user_id,
                document_id=document_id,
                question=question,
                top_k=settings.rag_top_k,
                min_score=settings.rag_min_score,
            )
            context = format_context(passages, settings.rag_max_context_chars)
            if context:
                sources = [
                    SourceRef(page_start=p.page_start, page_end=p.page_end, score=round(p.score, 4))
                    for p in passages
                ]
                return context, sources, True
        except Exception:
            pass
    if settings.rag_fallback_full_document and len(full_text) <= MAX_DOCUMENT_CHARS:
        return full_text, [], False
    raise HTTPException(
        status_code=503,
        detail="La recherche sémantique est indisponible et le document est trop long"
        " pour être analysé en entier.",
    )


@router.post("/explain")
async def explain(
    body: ExplainRequest,
    user: CurrentUser,
    db: Db,
    client: Annotated[httpx.AsyncClient, Depends(get_http_client)],
    settings: Annotated[Settings, Depends(get_settings)],
    service: Annotated[RetrievalService, Depends(get_retrieval)],
) -> ExplainResponse:
    context_text: str | None = None
    document_text: str | None = None
    sources: list[SourceRef] = []
    label = body.text
    if body.document_id is not None:
        row = db.execute(
            "SELECT filename, text, content FROM documents WHERE id = ? AND user_id = ?",
            (body.document_id, user.id),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Document introuvable.")
        document_text = row["text"]
        # le document entier n'est pas rejou├® dans le journal
        label = f"[{row['filename']}] {body.text}"
        context_text, sources, _ = await _document_context(
            service=service,
            settings=settings,
            user_id=user.id,
            document_id=body.document_id,
            content=row["content"],
            full_text=document_text,
            question=body.text,
        )

    started = time.perf_counter()
    try:
        result = await explain_clause(
            client, settings, body.text, context_text if body.document_id else None
        )
    except LLMError as exc:
        _log_call(db, user.id, settings.llm_model, label, None, exc.message, started)
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None

    # V├®rification de la citation : un extrait absent du document est ├®cart├®.
    extrait = result.extrait.strip()
    if document_text is None or _normalize(extrait) not in _normalize(document_text):
        extrait = ""
    _log_call(db, user.id, settings.llm_model, label, result.model_dump_json(), None, started)
    db.execute(
        "INSERT INTO explanations (user_id, clause, en_clair, a_retenir) VALUES (?, ?, ?, ?)",
        (user.id, label, result.en_clair, json.dumps(result.a_retenir, ensure_ascii=False)),
    )
    return ExplainResponse(
        en_clair=result.en_clair, a_retenir=result.a_retenir, extrait=extrait, sources=sources
    )


@router.get("/history")
def history(user: CurrentUser, db: Db) -> list[HistoryItem]:
    """Historique de l'utilisateur connect├® uniquement (filtr├® par user_id)."""
    rows = db.execute(
        "SELECT id, clause, en_clair, a_retenir, created_at FROM explanations"
        " WHERE user_id = ? ORDER BY id DESC LIMIT ?",
        (user.id, HISTORY_LIMIT),
    ).fetchall()
    return [
        HistoryItem(
            id=r["id"],
            clause=r["clause"],
            en_clair=r["en_clair"],
            a_retenir=json.loads(r["a_retenir"]),
            created_at=r["created_at"],
        )
        for r in rows
    ]


@router.get("/llm-logs")
def llm_logs(user: CurrentUser, db: Db) -> list[LogItem]:
    """Journal des appels au LLM de l'utilisateur connect├® uniquement."""
    rows = db.execute(
        "SELECT id, model, request, response, error, duration_ms, created_at FROM llm_logs"
        " WHERE user_id = ? ORDER BY id DESC LIMIT ?",
        (user.id, HISTORY_LIMIT),
    ).fetchall()
    return [LogItem(**dict(row)) for row in rows]
