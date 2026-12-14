"""Routes de recherche s├®mantique et d'indexation des documents."""

from dataclasses import asdict
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.auth import CurrentUser
from app.api.health import get_http_client
from app.config import Settings, get_settings
from app.db import Db
from app.services import reperes
from app.services.embeddings import Embedder, EmbeddingError, OllamaEmbedder
from app.services.retrieval import RetrievalService, build_vector_store

router = APIRouter(prefix="/api/documents", tags=["retrieval"])


def get_embedder(
    client: Annotated[httpx.AsyncClient, Depends(get_http_client)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Embedder:
    return OllamaEmbedder(client, settings)


def get_retrieval(
    db: Db,
    settings: Annotated[Settings, Depends(get_settings)],
    embedder: Annotated[Embedder, Depends(get_embedder)],
) -> RetrievalService:
    return RetrievalService(embedder, build_vector_store(settings, db))


def _pages_of(document_id: int, user: CurrentUser, db: Db) -> list[str]:
    row = db.execute(
        "SELECT content FROM documents WHERE id = ? AND user_id = ?", (document_id, user.id)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Document introuvable.")
    return reperes.extract_pages(row["content"])


def _ensure_configured(settings: Settings) -> None:
    if not settings.embedding_base_url:
        raise HTTPException(
            status_code=503,
            detail="La recherche s├®mantique n'est pas configur├®e (EMBEDDING_BASE_URL vide).",
        )


@router.get("/{document_id}/retrieve")
async def retrieve_document(
    document_id: int,
    user: CurrentUser,
    db: Db,
    settings: Annotated[Settings, Depends(get_settings)],
    service: Annotated[RetrievalService, Depends(get_retrieval)],
    q: str = Query(min_length=2, max_length=500),
    top_k: int = Query(default=5, ge=1, le=20),
) -> dict:
    """Passages les plus pertinents du document pour une question, par similarit├®."""
    _ensure_configured(settings)
    pages = _pages_of(document_id, user, db)
    try:
        await service.ensure_indexed(
            user_id=user.id,
            document_id=document_id,
            pages=pages,
            budget_tokens=settings.chunk_budget_tokens,
        )
        passages = await service.retrieve(
            user_id=user.id,
            document_id=document_id,
            query=q.strip(),
            top_k=top_k,
            min_score=settings.retrieval_min_score,
        )
    except EmbeddingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None
    return {
        "q": q.strip(),
        "top_k": top_k,
        "passages": [asdict(passage) for passage in passages],
    }


@router.post("/{document_id}/index")
async def index_document(
    document_id: int,
    user: CurrentUser,
    db: Db,
    settings: Annotated[Settings, Depends(get_settings)],
    service: Annotated[RetrievalService, Depends(get_retrieval)],
) -> dict:
    """(Re)calcule les blocs et leurs vecteurs pour un document de l'utilisateur."""
    _ensure_configured(settings)
    pages = _pages_of(document_id, user, db)
    try:
        count = await service.index_document(
            user_id=user.id,
            document_id=document_id,
            pages=pages,
            budget_tokens=settings.chunk_budget_tokens,
        )
    except EmbeddingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None
    return {"indexed": True, "chunks": count}
