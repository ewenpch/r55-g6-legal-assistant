"""Contrat de l'agent : mémoire, suspension, décision et validation serveur."""

import asyncio
import json

import httpx
import pytest

from app.config import Settings
from app.services.agent import Tool, run_agent, run_tool
from app.services.agent_memory import Conversation, get_conversation


def action_tool(executed: list) -> Tool:
    def validate(args):
        if not args["titre"].strip():
            raise ValueError("titre vide")

    async def execute(args):
        executed.append(args.copy())
        return "Action effectuée."

    return Tool(
        name="action_test",
        description="Action simulée pour vérifier l'accord.",
        parameters={
            "type": "object",
            "properties": {"titre": {"type": "string"}},
            "required": ["titre"],
            "additionalProperties": False,
        },
        run=execute,
        requires_confirmation=True,
        validate=validate,
    )


def test_action_waits_then_executes_once_after_confirmation():
    async def scenario():
        executed = []
        tool = action_tool(executed)
        conversation = Conversation()
        messages = []

        def handler(request):
            messages.append(json.loads(request.content))
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call1",
                                        "function": {
                                            "name": tool.name,
                                            "arguments": '{"titre":"Rappel fictif"}',
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await run_agent(
                client,
                Settings(_env_file=None, llm_api_key="fake"),
                "Crée le rappel",
                available_tools=[tool],
                propose_action=conversation.propose,
            )
        assert executed == []
        assert len(messages) == 1
        assert result.confirmation["arguments"] == {"titre": "Rappel fictif"}
        identifier = result.confirmation["id"]
        # Modifier la réponse retournée au client ne change pas la proposition serveur.
        result.confirmation["arguments"]["titre"] = "modifié"
        await conversation.decide(identifier, True, [tool])
        assert executed == [{"titre": "Rappel fictif"}]
        with pytest.raises(ValueError, match="déjà traitée"):
            await conversation.decide(identifier, True, [tool])

    asyncio.run(scenario())


def test_cancel_and_expiry_never_execute():
    async def scenario():
        executed = []
        tool = action_tool(executed)
        conversation = Conversation()
        pending = conversation.propose(tool, {"titre": "Exemple"})
        assert await conversation.decide(pending["id"], False, [tool]) == "Action annulée."
        pending = conversation.propose(tool, {"titre": "Exemple"})
        conversation.pending["expires"] = 0
        with pytest.raises(ValueError):
            await conversation.decide(pending["id"], True, [tool])
        assert executed == []

    asyncio.run(scenario())


def test_action_cannot_bypass_guard_and_revalidates_before_execution():
    async def scenario():
        executed = []
        tool = action_tool(executed)
        _, error = await run_tool({tool.name: tool}, tool.name, {"titre": "Exemple"})
        assert "confirmation" in error
        conversation = Conversation()
        pending = conversation.propose(tool, {"titre": "Exemple"})

        def reject(args):
            raise ValueError("La cible n'existe plus")

        tool.validate = reject
        result = await conversation.decide(pending["id"], True, [tool])
        assert "n'existe plus" in result
        assert executed == []

    asyncio.run(scenario())


def test_invalid_arguments_never_execute():
    async def scenario():
        executed = []
        tool = action_tool(executed)
        for args in (
            '{"titre":',
            "[]",
            "{}",
            '{"titre": 3}',
            '{"titre":"x","extra":true}',
            '{"titre":" "}',
        ):
            _, result = await run_tool({tool.name: tool}, tool.name, args, confirmed=True)
            assert result.startswith("Erreur")
        assert executed == []

    asyncio.run(scenario())


def test_memory_is_bounded_and_isolated_by_session_document_and_database():
    conversation = get_conversation("test-db", "session-a", 1)
    for i in range(12):
        conversation.remember(f"Question {i}", f"Réponse {i}")
    assert len(conversation.history) == 20
    assert conversation.history[0]["content"] == "Question 2"
    assert get_conversation("test-db", "session-a", 1) is conversation
    assert get_conversation("test-db", "session-b", 1).history == []
    assert get_conversation("test-db", "session-a", 2).history == []
    assert get_conversation("another-db", "session-a", 1).history == []


def test_previous_exchange_is_sent_to_the_model():
    async def scenario():
        seen = []

        def handler(request):
            seen.append(json.loads(request.content))
            return httpx.Response(200, json={"choices": [{"message": {"content": "Suite"}}]})

        history = [
            {"role": "user", "content": "Le préavis dure trois mois"},
            {"role": "assistant", "content": "D'accord"},
        ]
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await run_agent(
                client,
                Settings(_env_file=None, llm_api_key="fake"),
                "Et à partir de jeudi ?",
                history=history,
            )
        assert seen[0]["messages"][1:3] == history

    asyncio.run(scenario())
