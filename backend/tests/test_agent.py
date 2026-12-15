"""Agent à outils : boucle de function calling contre un faux LLM scripté."""

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import date

import httpx
import pymupdf
import pytest
from fastapi.testclient import TestClient

from app.api.agent import get_agent_tools
from app.api.health import get_http_client
from app.config import Settings, get_settings
from app.main import app
from app.services.agent import Tool, add_duration, build_tools, calculer_echeance, run_tool

PAGE_1 = "Article 1 - Le loyer mensuel est de 750 euros."
PAGE_2 = "Article 7 - Le préavis du locataire est de trois mois."

SEEN: list[dict] = []
# Réponses successives du faux LLM : un message d'assistant par tour.
SCRIPT: list[dict] = []


def tool_call(name: str, arguments: dict, call_id: str = "c1") -> dict:
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)},
            }
        ],
    }


def answer(text: str) -> dict:
    return {"role": "assistant", "content": text}


def make_pdf() -> bytes:
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), PAGE_1)
    doc.new_page().insert_text((72, 72), PAGE_2)
    return doc.tobytes()


@pytest.fixture(autouse=True)
def _setup(tmp_path):
    SEEN.clear()
    SCRIPT.clear()
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None,
        llm_api_key="k",
        database_path=tmp_path / "t.db",
        embedding_base_url="",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        SEEN.append(json.loads(request.content))
        message = SCRIPT.pop(0) if SCRIPT else tool_call("lister_reperes", {})
        return httpx.Response(200, json={"choices": [{"message": message}]})

    async def _client() -> AsyncIterator[httpx.AsyncClient]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            yield client

    app.dependency_overrides[get_http_client] = _client
    yield
    app.dependency_overrides.clear()


def _login(client: TestClient, email: str = "a@b.fr") -> None:
    client.post("/api/auth/register", json={"email": email, "password": "motdepasse1"})


def _upload(client: TestClient) -> int:
    files = {"file": ("bail.pdf", make_pdf(), "application/pdf")}
    return client.post("/api/documents", files=files).json()["id"]


def test_agent_uses_a_tool_then_answers() -> None:
    SCRIPT.extend(
        [
            tool_call("rechercher_dans_document", {"expression": "préavis"}),
            answer("Le préavis est de trois mois (p. 2)."),
        ]
    )
    with TestClient(app) as client:
        _login(client)
        doc_id = _upload(client)
        response = client.post(
            "/api/agent", json={"message": "Quel est le préavis ?", "document_id": doc_id}
        )

    assert response.status_code == 200
    body = response.json()
    assert body["reponse"] == "Le préavis est de trois mois (p. 2)."
    assert body["tours"] == 2
    assert [step["outil"] for step in body["etapes"]] == ["rechercher_dans_document"]
    assert "trois mois" in body["etapes"][0]["resultat"]

    # 1er appel : la question + la liste des outils (les fiches), choix libre.
    first = SEEN[0]
    names = {tool["function"]["name"] for tool in first["tools"]}
    assert {"rechercher_dans_document", "lire_page", "calculer_echeance"} <= names
    assert first["tool_choice"] == "auto"
    assert "<demande>" in first["messages"][1]["content"]
    # 2e appel : le résultat de l'outil est renvoyé au LLM avec l'id de l'appel.
    tool_message = SEEN[1]["messages"][-1]
    assert tool_message["role"] == "tool"
    assert tool_message["tool_call_id"] == "c1"
    assert "Le préavis du locataire est de trois mois" in tool_message["content"]


def test_agent_answers_without_tool_when_not_needed() -> None:
    SCRIPT.append(answer("Je ne peux aider que sur des contrats."))
    with TestClient(app) as client:
        _login(client)
        response = client.post("/api/agent", json={"message": "Capitale de l'Australie ?"})

    assert response.status_code == 200
    assert response.json()["etapes"] == []
    assert response.json()["tours"] == 1
    # Sans document : seuls les outils sans document sont proposés.
    names = {tool["function"]["name"] for tool in SEEN[0]["tools"]}
    assert names == {"definir_terme", "calculer_echeance"}


def test_agent_stops_after_five_tours() -> None:
    # Le faux LLM redemande sans fin un outil ; au 5e tour les outils sont retirés.
    SCRIPT.extend([tool_call("lister_reperes", {}, f"c{i}") for i in range(4)])
    SCRIPT.append(answer("Voici ce que j'ai trouvé."))
    with TestClient(app) as client:
        _login(client)
        doc_id = _upload(client)
        response = client.post("/api/agent", json={"message": "Tout ?", "document_id": doc_id})

    assert response.status_code == 200
    assert response.json()["tours"] == 5
    assert len(SEEN) == 5
    assert len(response.json()["etapes"]) == 4
    assert SEEN[-1]["tool_choice"] == "none"


def test_agent_reads_a_page_and_reports_bad_arguments_to_the_llm() -> None:
    SCRIPT.extend(
        [
            tool_call("lire_page", {"numero": 9}, "c1"),
            tool_call("lire_page", {"numero": 1}, "c2"),
            tool_call("outil_inconnu", {}, "c3"),
            answer("Le loyer est de 750 euros (p. 1)."),
        ]
    )
    with TestClient(app) as client:
        _login(client)
        doc_id = _upload(client)
        response = client.post(
            "/api/agent", json={"message": "Quel loyer ?", "document_id": doc_id}
        )

    steps = response.json()["etapes"]
    assert steps[0]["resultat"].startswith("Erreur : « numero » doit être une page entre 1 et 2")
    assert "750 euros" in steps[1]["resultat"]
    assert "n'existe pas" in steps[2]["resultat"]


def test_agent_is_logged_and_requires_login() -> None:
    SCRIPT.append(answer("Réponse."))
    with TestClient(app) as client:
        assert client.post("/api/agent", json={"message": "x"}).status_code == 401
        _login(client)
        client.post("/api/agent", json={"message": "Bonjour"})
        logs = client.get("/api/llm-logs").json()

    assert logs[0]["request"] == "[agent] Bonjour"
    assert json.loads(logs[0]["response"]) == {"reponse": "Réponse.", "outils": []}


def test_agent_refuses_another_users_document_and_empty_message() -> None:
    with TestClient(app) as client:
        _login(client, "a@b.fr")
        doc_id = _upload(client)
        client.post("/api/auth/logout")
        _login(client, "c@d.fr")
        other = client.post("/api/agent", json={"message": "Préavis ?", "document_id": doc_id})
        empty = client.post("/api/agent", json={"message": "   "})

    assert other.status_code == 404
    assert empty.status_code == 422
    assert SEEN == []


def test_agent_without_api_key_returns_503(tmp_path) -> None:
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None, llm_api_key="", database_path=tmp_path / "k.db", embedding_base_url=""
    )
    with TestClient(app) as client:
        _login(client)
        response = client.post("/api/agent", json={"message": "Bonjour"})
    assert response.status_code == 503


# --- Outils seuls ---------------------------------------------------------------------


def test_add_duration_clamps_to_end_of_month() -> None:
    assert add_duration(date(2026, 11, 30), 3, "mois") == date(2027, 2, 28)
    assert add_duration(date(2026, 12, 14), 1, "ans") == date(2027, 12, 14)
    assert add_duration(date(2026, 12, 14), 2, "semaines") == date(2026, 12, 28)


def _run_tool(name: str, arguments: str) -> str:
    tools = {tool.name: tool for tool in build_tools(None)}
    return asyncio.run(run_tool(tools, name, arguments))[1]


def test_calculer_echeance_and_errors() -> None:
    args = {"date_depart": "14/12/2026", "nombre": 3, "unite": "mois"}
    result = json.loads(asyncio.run(calculer_echeance(args)))
    assert result["echeance"] == "14/03/2027"

    assert _run_tool("calculer_echeance", '{"nombre": 3, "unite": "siècles"}').startswith("Erreur")
    assert _run_tool("calculer_echeance", '{"nombre": true, "unite": "mois"}').startswith("Erreur")
    assert _run_tool(
        "calculer_echeance", '{"date_depart": "31/02/2026", "nombre": 1, "unite": "mois"}'
    ).startswith("Erreur")


def test_definir_terme_uses_the_glossary() -> None:
    assert "Délai à respecter" in _run_tool("definir_terme", '{"terme": "Préavis"}')
    assert '"definition": null' in _run_tool("definir_terme", '{"terme": "usufruit"}')


def test_agent_remembers_followup_and_can_clear_memory() -> None:
    SCRIPT.extend([answer("Le préavis"), answer("Suite"), answer("Nouvelle conversation")])
    with TestClient(app) as client:
        _login(client)
        client.post("/api/agent", json={"message": "Explique le préavis"})
        client.post("/api/agent", json={"message": "Et sa durée ?"})
        assert SEEN[1]["messages"][1]["content"] == "Explique le préavis"
        assert client.delete("/api/agent/memory").status_code == 204
        client.post("/api/agent", json={"message": "Bonjour"})
    assert len(SEEN[2]["messages"]) == 2


def test_confirmation_api_is_session_bound_and_cannot_replay() -> None:
    executed = []

    async def execute(args):
        executed.append(args)
        return "Fait"

    tool = Tool(
        "action_test",
        "Action fictive",
        {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        execute,
        requires_confirmation=True,
        validate=lambda args: None,
    )
    app.dependency_overrides[get_agent_tools] = lambda: lambda document: [tool]
    SCRIPT.append(tool_call(tool.name, {}))
    with TestClient(app) as client, TestClient(app) as other:
        _login(client)
        _login(other, "autre@exemple.fr")
        response = client.post("/api/agent", json={"message": "Fais cette action"})
        assert response.status_code == 200
        identifier = response.json()["confirmation"]["id"]
        assert executed == []
        body = {"action_id": identifier, "confirmer": True}
        assert other.post("/api/agent/actions/decision", json=body).status_code == 409
        assert client.post("/api/agent/actions/decision", json=body).status_code == 200
        assert executed == [{}]
        assert client.post("/api/agent/actions/decision", json=body).status_code == 409


def test_logout_starts_with_empty_agent_memory() -> None:
    SCRIPT.extend([answer("Première réponse"), answer("Seconde réponse")])
    with TestClient(app) as client:
        _login(client)
        client.post("/api/agent", json={"message": "Ancienne demande"})
        client.post("/api/auth/logout")
        client.post("/api/auth/login", json={"email": "a@b.fr", "password": "motdepasse1"})
        client.post("/api/agent", json={"message": "Nouvelle demande"})
    assert len(SEEN[1]["messages"]) == 2
