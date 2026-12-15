"""Mémoire serveur bornée et propositions d'actions éphémères, sans persistance."""

import asyncio
import copy
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

from app.services.agent import Tool, run_tool

TTL_SECONDS = 1800
MAX_CONVERSATIONS = 256
MAX_EXCHANGES = 10


@dataclass
class Conversation:
    history: list[dict[str, Any]] = field(default_factory=list)
    pending: dict[str, Any] | None = None
    updated: float = field(default_factory=time.monotonic)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def remember(self, message: str, response: str) -> None:
        self.history.extend(
            [
                {"role": "user", "content": message[:2000]},
                {"role": "assistant", "content": response[:4000]},
            ]
        )
        self.history = self.history[-MAX_EXCHANGES * 2 :]
        self.updated = time.monotonic()

    def propose(self, tool: Tool, arguments: dict[str, Any]) -> dict[str, Any]:
        self.pending = {
            "id": secrets.token_urlsafe(24),
            "outil": tool.name,
            "description": tool.description,
            "arguments": copy.deepcopy(arguments),
            "expires": time.monotonic() + TTL_SECONDS,
        }
        self.updated = time.monotonic()
        return {
            key: copy.deepcopy(value) for key, value in self.pending.items() if key != "expires"
        }

    async def decide(self, action_id: str, confirm: bool, tools: list[Tool]) -> str:
        pending = self.pending
        if pending is None or pending["id"] != action_id or pending["expires"] <= time.monotonic():
            raise ValueError("Action absente, expirée ou déjà traitée.")
        # Consommée avant exécution : un double clic ne peut pas rejouer l'action.
        self.pending = None
        if not confirm:
            result = "Action annulée."
        else:
            by_name = {tool.name: tool for tool in tools}
            tool = by_name.get(pending["outil"])
            if tool is None or not tool.requires_confirmation:
                raise ValueError("Cette action n'est plus disponible.")
            _, result = await run_tool(by_name, tool.name, pending["arguments"], confirmed=True)
        self.remember("Décision sur l'action proposée", result)
        return result


_conversations: dict[tuple[str, str, int | None], Conversation] = {}


def forget_session(session_hash: str) -> None:
    for key in list(_conversations):
        if key[1] == session_hash:
            conversation = _conversations.pop(key)
            conversation.history.clear()
            conversation.pending = None


def get_conversation(namespace: str, session_hash: str, document_id: int | None) -> Conversation:
    now = time.monotonic()
    for key, conversation in list(_conversations.items()):
        if now - conversation.updated > TTL_SECONDS and not conversation.lock.locked():
            del _conversations[key]
    key = (namespace, session_hash, document_id)
    if key not in _conversations:
        if len(_conversations) >= MAX_CONVERSATIONS:
            candidates = [key for key, value in _conversations.items() if not value.lock.locked()]
            if not candidates:
                raise ValueError("Trop de conversations actives. Réessayez.")
            oldest = min(candidates, key=lambda key: _conversations[key].updated)
            del _conversations[oldest]
        _conversations[key] = Conversation()
    conversation = _conversations[key]
    if conversation.pending is not None and conversation.pending["expires"] <= now:
        conversation.pending = None
    conversation.updated = now
    return conversation
