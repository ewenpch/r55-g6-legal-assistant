"""Route de l'agent : un LLM qui utilise des outils sur le contrat de l'utilisateur."""

import json
import time
from dataclasses import asdict
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Cookie, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from app.api.auth import COOKIE_NAME, CurrentUser, _hash_token
from app.api.explain import _log_call
from app.api.health import get_http_client
from app.api.retrieval import get_retrieval
from app.config import Settings, get_settings
from app.db import Db
from app.services import reperes
from app.services.agent import DocumentContext, Tool, build_tools, run_agent
from app.services.agent_memory import Conversation, get_conversation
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
    confirmation: dict[str, Any] | None = None


def get_agent_tools() -> Any:
    """Point de raccordement pour le registre d'outils du groupe."""
    return build_tools


def conversation_for(
    user: CurrentUser,
    settings: Annotated[Settings, Depends(get_settings)],
    session: Annotated[str, Cookie(alias=COOKIE_NAME)],
    document_id: int | None = None,
) -> Conversation:
    return get_conversation(
        f"{settings.database_path}:{user.id}", _hash_token(session), document_id
    )


class ActionDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action_id: str = Field(min_length=1, max_length=128)
    confirmer: StrictBool
    document_id: int | None = None


def load_document(body_document_id, user, db, service, settings):
    if body_document_id is None:
        return None
    row = db.execute(
        "SELECT filename, content FROM documents WHERE id = ? AND user_id = ?",
        (body_document_id, user.id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Document introuvable.")
    return DocumentContext(
        user_id=user.id,
        document_id=body_document_id,
        filename=row["filename"],
        pages=reperes.extract_pages(row["content"]),
        retrieval=service if settings.rag_enabled else None,
        settings=settings,
    )


@router.post("/agent/actions/decision")
async def decide_action(
    body: ActionDecision,
    user: CurrentUser,
    db: Db,
    settings: Annotated[Settings, Depends(get_settings)],
    service: Annotated[RetrievalService, Depends(get_retrieval)],
    registry: Annotated[Any, Depends(get_agent_tools)],
    session: Annotated[str, Cookie(alias=COOKIE_NAME)],
) -> dict[str, str]:
    document = load_document(body.document_id, user, db, service, settings)
    conversation = conversation_for(user, settings, session, body.document_id)
    async with conversation.lock:
        try:
            result = await conversation.decide(body.action_id, body.confirmer, registry(document))
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
    return {"reponse": result}


@router.delete("/agent/memory", status_code=204)
async def clear_memory(
    conversation: Annotated[Conversation, Depends(conversation_for)],
) -> None:
    async with conversation.lock:
        conversation.history.clear()
        conversation.pending = None


@router.post("/agent")
async def agent(
    body: AgentRequest,
    user: CurrentUser,
    db: Db,
    client: Annotated[httpx.AsyncClient, Depends(get_http_client)],
    settings: Annotated[Settings, Depends(get_settings)],
    service: Annotated[RetrievalService, Depends(get_retrieval)],
    registry: Annotated[Any, Depends(get_agent_tools)],
    session: Annotated[str, Cookie(alias=COOKIE_NAME)],
) -> AgentResponse:
    """Pose une question à l'agent, qui choisit lui-même ses outils (5 tours au maximum)."""
    document = load_document(body.document_id, user, db, service, settings)
    label = f"[agent] {body.message}"
    if document is not None:
        label = f"[agent] [{document.filename}] {body.message}"

    started = time.perf_counter()
    try:
        conversation = conversation_for(user, settings, session, body.document_id)
        async with conversation.lock:
            if conversation.pending is not None:
                raise HTTPException(
                    status_code=409, detail="Confirmez ou annulez l'action en attente."
                )
            tools: list[Tool] = registry(document)
            result = await run_agent(
                client,
                settings,
                body.message,
                document,
                history=conversation.history,
                available_tools=tools,
                propose_action=conversation.propose,
            )
            conversation.remember(body.message, result.reponse)
    except LLMError as exc:
        _log_call(db, user.id, settings.llm_model, label, None, exc.message, started)
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None

    response = AgentResponse(
        reponse=result.reponse,
        etapes=[AgentStep(**asdict(step)) for step in result.etapes],
        tours=result.tours,
        confirmation=result.confirmation,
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
