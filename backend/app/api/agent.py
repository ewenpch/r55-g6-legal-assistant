"""Route de l'agent : un LLM qui utilise des outils sur le contrat de l'utilisateur."""

import json
import time
from dataclasses import asdict
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, field_validator

from app.api.auth import CurrentUser
from app.api.explain import _log_call
from app.api.health import get_http_client
from app.api.retrieval import get_retrieval
from app.config import Settings, get_settings
from app.db import Db
from app.services import reperes
from app.services.agent import DocumentContext, run_agent
from app.services.llm import LLMError
from app.services.retrieval import RetrievalService

router = APIRouter(prefix="/api", tags=["agent"])

MAX_MESSAGE_CHARS = 1000


class AgentRequest(BaseModel):
    message: str
    document_id: int | None = None

    @field_validator("message")
    @classmethod
    def _check_message(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Écrivez votre question.")
        if len(value) > MAX_MESSAGE_CHARS:
            raise ValueError(f"La question est trop longue ({MAX_MESSAGE_CHARS} caractères max).")
        return value


class AgentStep(BaseModel):
    outil: str
    arguments: dict[str, Any]
    resultat: str


class AgentResponse(BaseModel):
    reponse: str
    etapes: list[AgentStep]
    tours: int


@router.post("/agent")
async def agent(
    body: AgentRequest,
    user: CurrentUser,
    db: Db,
    client: Annotated[httpx.AsyncClient, Depends(get_http_client)],
    settings: Annotated[Settings, Depends(get_settings)],
    service: Annotated[RetrievalService, Depends(get_retrieval)],
) -> AgentResponse:
    """Pose une question à l'agent, qui choisit lui-même ses outils (5 tours au maximum)."""
    document: DocumentContext | None = None
    label = f"[agent] {body.message}"
    if body.document_id is not None:
        row = db.execute(
            "SELECT filename, content FROM documents WHERE id = ? AND user_id = ?",
            (body.document_id, user.id),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Document introuvable.")
        document = DocumentContext(
            user_id=user.id,
            document_id=body.document_id,
            filename=row["filename"],
            pages=reperes.extract_pages(row["content"]),
            retrieval=service if settings.rag_enabled else None,
            settings=settings,
        )
        label = f"[agent] [{row['filename']}] {body.message}"

    started = time.perf_counter()
    try:
        result = await run_agent(client, settings, body.message, document)
    except LLMError as exc:
        _log_call(db, user.id, settings.llm_model, label, None, exc.message, started)
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None

    response = AgentResponse(
        reponse=result.reponse,
        etapes=[AgentStep(**asdict(step)) for step in result.etapes],
        tours=result.tours,
    )
    journal = {"reponse": result.reponse, "outils": [s.outil for s in result.etapes]}
    _log_call(
        db,
        user.id,
        settings.llm_model,
        label,
        json.dumps(journal, ensure_ascii=False),
        None,
        started,
    )
    return response
