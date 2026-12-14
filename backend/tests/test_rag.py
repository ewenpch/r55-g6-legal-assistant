import json
from collections.abc import AsyncIterator, Callable

import httpx
import pymupdf
import pytest
from fastapi.testclient import TestClient

import app.api.explain as explain_module
from app.api.health import get_http_client
from app.api.retrieval import get_embedder
from app.config import Settings, get_settings
from app.main import app

ARTICLE_2 = "Article 2 - Le bail dure trois ans."
ARTICLE_3 = "Article 3 - Le preneur paie le loyer avant le 5."
SEEN: list[dict] = []
REPLY = {"extrait": ""}


class FakeEmbedder:
    dimension = 3
    model = "fake"

    def __init__(self, fn: Callable[[str], list[float]]) -> None:
        self.fn = fn

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [self.fn(text) for text in texts]


def zero_vector(_: str) -> list[float]:
    return [0.0, 0.0, 0.0]


def loyer_vector(text: str) -> list[float]:
    if "loyer" in text.casefold():
        return [1.0, 0.0, 0.0]
    return [0.0, 1.0, 0.0]


def make_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), ARTICLE_2)
    page.insert_text((72, 100), ARTICLE_3)
    return doc.tobytes()


def _settings(tmp_path, **overrides) -> Settings:
    values = {
        "_env_file": None,
        "llm_api_key": "k",
        "llm_model": "m",
        "database_path": tmp_path / "t.db",
        "embedding_base_url": "http://ollama.test",
        "embedding_model": "fake",
        "embedding_dim": 3,
        "chunk_budget_tokens": 16,
        "rag_min_score": 0.5,
        "retrieval_min_score": 0.5,
        "rag_top_k": 3,
        "rag_max_context_chars": 2000,
    }
    values.update(overrides)
    return Settings(**values)


@pytest.fixture
def setup(tmp_path):
    SEEN.clear()
    REPLY["extrait"] = ""
    app.dependency_overrides[get_settings] = lambda: _settings(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        SEEN.append(json.loads(request.content))
        content = json.dumps({"en_clair": "OK", "a_retenir": [], "extrait": REPLY["extrait"]})
        return httpx.Response(
            200, json={"choices": [{"message": {"content": content}}]}, request=request
        )

    async def _client() -> AsyncIterator[httpx.AsyncClient]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            yield client

    app.dependency_overrides[get_http_client] = _client
    yield
    app.dependency_overrides.clear()


def use_embedder(fn: Callable[[str], list[float]]) -> None:
    embedder = FakeEmbedder(fn)
    app.dependency_overrides[get_embedder] = lambda: embedder


def _login(client: TestClient, email: str = "a@b.fr") -> TestClient:
    client.post("/api/auth/register", json={"email": email, "password": "motdepasse1"})
    return client


def _upload(client: TestClient) -> int:
    files = {"file": ("bail.pdf", make_pdf(), "application/pdf")}
    return client.post("/api/documents", files=files).json()["id"]


def _explain(client: TestClient, document_id: int, text: str = "Explique la clause 3"):
    return client.post("/api/explain", json={"text": text, "document_id": document_id})


def test_rag_sends_only_relevant_passages(setup) -> None:
    use_embedder(zero_vector)

    with TestClient(app) as client:
        _login(client)
        response = _explain(client, _upload(client))

    assert response.status_code == 200
    message = SEEN[0]["messages"][1]["content"]
    assert "<document>" in message
    assert "Article 3" in message
    assert "Article 2" not in message
    assert "[pages 1-1]" in message
    assert "<demande>\nExplique la clause 3\n</demande>" in message


def test_rag_uses_semantic_similarity(setup) -> None:
    use_embedder(loyer_vector)

    with TestClient(app) as client:
        _login(client)
        response = _explain(client, _upload(client), "Quel est le montant du loyer ?")

    assert response.status_code == 200
    message = SEEN[0]["messages"][1]["content"]
    assert "loyer" in message.casefold()
    assert "bail" not in message.casefold()


def test_rag_citation_is_checked_against_full_document(setup) -> None:
    use_embedder(zero_vector)
    REPLY["extrait"] = ARTICLE_2

    with TestClient(app) as client:
        _login(client)
        response = _explain(client, _upload(client))

    assert response.status_code == 200
    assert "bail" in response.json()["extrait"]
    assert "Article 2" not in SEEN[0]["messages"][1]["content"]


def test_rag_invented_quote_is_discarded(setup) -> None:
    use_embedder(zero_vector)
    REPLY["extrait"] = "Article 9 - Le loyer est gratuit."

    with TestClient(app) as client:
        _login(client)
        response = _explain(client, _upload(client))

    assert response.status_code == 200
    assert response.json()["extrait"] == ""


def test_fallback_when_embeddings_disabled(setup, tmp_path) -> None:
    app.dependency_overrides[get_settings] = lambda: _settings(tmp_path, embedding_base_url="")

    with TestClient(app) as client:
        _login(client)
        response = _explain(client, _upload(client))

    assert response.status_code == 200
    message = SEEN[0]["messages"][1]["content"]
    assert ARTICLE_2 in message
    assert ARTICLE_3 in message


def test_fallback_refuses_too_long_document(setup, tmp_path, monkeypatch) -> None:
    app.dependency_overrides[get_settings] = lambda: _settings(tmp_path, embedding_base_url="")
    monkeypatch.setattr(explain_module, "MAX_DOCUMENT_CHARS", 5)

    with TestClient(app) as client:
        _login(client)
        response = _explain(client, _upload(client))

    assert response.status_code == 503
    assert SEEN == []


def test_retrieve_endpoint_returns_passages(setup) -> None:
    use_embedder(loyer_vector)

    with TestClient(app) as client:
        _login(client)
        doc_id = _upload(client)
        response = client.get(
            f"/api/documents/{doc_id}/retrieve", params={"q": "loyer", "top_k": 3}
        )

    assert response.status_code == 200
    data = response.json()
    assert data["q"] == "loyer"
    assert data["passages"]
    assert all("loyer" in passage["text"].casefold() for passage in data["passages"])
    assert all("page_start" in passage and "score" in passage for passage in data["passages"])


def test_retrieve_requires_embeddings(setup, tmp_path) -> None:
    app.dependency_overrides[get_settings] = lambda: _settings(tmp_path, embedding_base_url="")

    with TestClient(app) as client:
        _login(client)
        doc_id = _upload(client)
        response = client.get(f"/api/documents/{doc_id}/retrieve", params={"q": "loyer"})

    assert response.status_code == 503


def test_retrieve_is_private(setup) -> None:
    use_embedder(loyer_vector)

    with TestClient(app) as alice, TestClient(app) as bob:
        _login(alice, "alice@x.fr")
        _login(bob, "bob@x.fr")
        doc_id = _upload(alice)
        response = bob.get(f"/api/documents/{doc_id}/retrieve", params={"q": "loyer"})

    assert response.status_code == 404
