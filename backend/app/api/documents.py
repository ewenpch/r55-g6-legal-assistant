"""D├®p├┤t de PDF : validation, extraction du texte page par page, conservation par utilisateur."""

from typing import Annotated

from typing import Annotated

import pymupdf
from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile
from pydantic import BaseModel

from app.api.auth import CurrentUser
from app.api.retrieval import get_retrieval
from app.config import Settings, get_settings
from app.db import Db
from app.services import reperes
from app.services.embeddings import EmbeddingError
from app.services.retrieval import RetrievalService

router = APIRouter(prefix="/api/documents", tags=["documents"])

MAX_BYTES = 5 * 1024 * 1024
MAX_PAGES = 10
MIN_TEXT_CHARS = 20


class DocumentSummary(BaseModel):
    id: int
    filename: str
    size: int
    pages: int
    created_at: str
    indexed: bool = False


class DocumentDetail(DocumentSummary):
    text: str


def _extract_text(data: bytes) -> tuple[int, str, list[str]]:
    """Renvoie (nombre de pages, texte joint, texte par page) ou lève une HTTPException."""
    if not data.startswith(b"%PDF"):
        raise HTTPException(status_code=400, detail="Ce fichier n'est pas un vrai PDF.")
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception:
        raise HTTPException(status_code=400, detail="Ce PDF est illisible ou corrompu.") from None
    with doc:
        if doc.needs_pass:
            raise HTTPException(status_code=400, detail="Ce PDF est prot├®g├® par un mot de passe.")
        if doc.page_count > MAX_PAGES:
            raise HTTPException(
                status_code=422,
                detail=f"Ce PDF a {doc.page_count} pages ({MAX_PAGES} maximum).",
            )
        page_texts = [page.get_text().strip() for page in doc]
        text = "\n\n".join(page_texts).strip()
        pages = doc.page_count
    if len(text) < MIN_TEXT_CHARS:
        raise HTTPException(
            status_code=422,
            detail="Aucun texte extractible : ce PDF est peut-├¬tre un scan.",
        )
    return pages, text, page_texts


@router.post("", status_code=201)
async def upload(
    file: UploadFile,
    user: CurrentUser,
    db: Db,
    settings: Annotated[Settings, Depends(get_settings)],
    service: Annotated[RetrievalService, Depends(get_retrieval)],
) -> DocumentSummary:
    filename = (file.filename or "").strip()
    if not filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Seuls les fichiers .pdf sont accept├®s.")
    data = await file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(status_code=413, detail="Le fichier dépasse 5 Mo.")
    pages, text, page_texts = _extract_text(data)
    cursor = db.execute(
        "INSERT INTO documents (user_id, filename, size, pages, text, content)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (user.id, filename[:200], len(data), pages, text, data),
    )
    document_id = cursor.lastrowid
    indexed = False
    if settings.embedding_base_url:
        try:
            count = await service.index_document(
                user_id=user.id,
                document_id=document_id,
                pages=page_texts,
                budget_tokens=settings.chunk_budget_tokens,
            )
            indexed = count > 0
        except EmbeddingError:
            indexed = False
    row = db.execute(
        "SELECT id, filename, size, pages, created_at FROM documents WHERE id = ?",
        (document_id,),
    ).fetchone()
    return DocumentSummary(**dict(row), indexed=indexed)


@router.get("")
def list_documents(user: CurrentUser, db: Db) -> list[DocumentSummary]:
    rows = db.execute(
        "SELECT id, filename, size, pages, created_at FROM documents"
        " WHERE user_id = ? ORDER BY id DESC",
        (user.id,),
    ).fetchall()
    return [DocumentSummary(**dict(row)) for row in rows]


@router.get("/{document_id}")
def get_document(document_id: int, user: CurrentUser, db: Db) -> DocumentDetail:
    row = db.execute(
        "SELECT id, filename, size, pages, created_at, text FROM documents"
        " WHERE id = ? AND user_id = ?",
        (document_id, user.id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Document introuvable.")
    return DocumentDetail(**dict(row))


def _pages_of(document_id: int, user: CurrentUser, db: Db) -> list[str]:
    row = db.execute(
        "SELECT content FROM documents WHERE id = ? AND user_id = ?", (document_id, user.id)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Document introuvable.")
    return reperes.extract_pages(row["content"])


@router.get("/{document_id}/reperes")
def get_reperes(document_id: int, user: CurrentUser, db: Db) -> dict[str, list[dict]]:
    """Montants, dates, dur├®es et termes juridiques du document, sans IA."""
    return reperes.find_reperes(_pages_of(document_id, user, db))


@router.get("/{document_id}/search")
def search_document(
    document_id: int,
    user: CurrentUser,
    db: Db,
    q: str = Query(min_length=2, max_length=100),
) -> dict:
    """Recherche d'un mot ou d'une expression dans le document, sans IA."""
    total, hits = reperes.search(_pages_of(document_id, user, db), q.strip())
    return {"q": q.strip(), "total": total, "resultats": hits}


@router.delete("/{document_id}", status_code=204)
def delete_document(document_id: int, user: CurrentUser, db: Db) -> None:
    cursor = db.execute(
        "DELETE FROM documents WHERE id = ? AND user_id = ?", (document_id, user.id)
    )
    if cursor.rowcount == 0:
        raise HTTPException(status_code=404, detail="Document introuvable.")
