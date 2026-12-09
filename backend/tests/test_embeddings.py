import asyncio
import json
from collections.abc import Callable

import httpx
import pytest

from app.config import Settings
from app.services.embeddings import (
    EmbeddingError,
    OllamaEmbedder,
    cosine_similarity,
    from_blob,
    normalize,
    to_blob,
)

Handler = Callable[[httpx.Request], httpx.Response]


def make_settings(**overrides) -> Settings:
    return Settings(
        _env_file=None,
        embedding_base_url="http://ollama.test",
        embedding_model="nomic-embed-text",
        embedding_dim=3,
        embedding_batch_size=2,
        embedding_timeout=1.0,
        **overrides,
    )


def embed(handler: Handler, texts: list[str], settings: Settings | None = None):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await OllamaEmbedder(client, settings or make_settings()).embed(texts)

    return asyncio.run(run())


def test_cosine_similarity_cases() -> None:
    assert cosine_similarity([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert cosine_similarity([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)
    assert cosine_similarity([1.0, 0.0], [-1.0, 0.0]) == pytest.approx(-1.0)
    assert cosine_similarity([0.0, 0.0], [1.0, 0.0]) == 0.0
    with pytest.raises(ValueError):
        cosine_similarity([1.0], [1.0, 0.0])


def test_normalize_and_blob_roundtrip() -> None:
    vector = normalize([3.0, 4.0])
    assert vector == pytest.approx([0.6, 0.8])
    assert normalize([0.0, 0.0]) == [0.0, 0.0]
    assert from_blob(to_blob([1.5, -2.25, 0.0])) == pytest.approx([1.5, -2.25, 0.0])


def test_embed_parses_batches() -> None:
    batches: list[list[str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        batches.append(body["input"])
        return httpx.Response(
            200,
            json={"embeddings": [[float(len(text))] * 3 for text in body["input"]]},
            request=request,
        )

    vectors = embed(handler, ["a", "bb", "ccc"])

    assert batches == [["a", "bb"], ["ccc"]]
    assert len(vectors) == 3
    assert vectors[2] == [3.0, 3.0, 3.0]


def test_legacy_endpoint_is_used_when_embed_is_absent() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/embed":
            return httpx.Response(404, text="404 page not found", request=request)
        return httpx.Response(200, json={"embedding": [1.0, 2.0, 3.0]}, request=request)

    vectors = embed(handler, ["a", "b"])

    assert vectors == [[1.0, 2.0, 3.0], [1.0, 2.0, 3.0]]


def test_missing_model_is_reported() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404,
            json={"error": 'model "nomic-embed-text" not found, try pulling it first'},
            request=request,
        )

    with pytest.raises(EmbeddingError) as error:
        embed(handler, ["a"])

    assert error.value.status_code == 503
    assert "ollama pull nomic-embed-text" in error.value.message


@pytest.mark.parametrize("status", [401, 403, 500])
def test_http_errors_are_mapped(status: int) -> None:
    with pytest.raises(EmbeddingError) as error:
        embed(lambda request: httpx.Response(status, json={"error": "x"}, request=request), ["a"])

    assert error.value.status_code == 502


def test_timeout_is_mapped() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(EmbeddingError) as error:
        embed(handler, ["a"])

    assert error.value.status_code == 504


def test_unreachable_is_mapped() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    with pytest.raises(EmbeddingError) as error:
        embed(handler, ["a"])

    assert error.value.status_code == 503


@pytest.mark.parametrize(
    "payload",
    [
        {"nope": []},
        {"embeddings": [[1.0, 2.0]]},
        {"embeddings": [[1.0, 2.0, 3.0], [1.0, 2.0, 3.0]]},
    ],
)
def test_malformed_responses_are_rejected(payload: dict) -> None:
    with pytest.raises(EmbeddingError) as error:
        embed(lambda request: httpx.Response(200, json=payload, request=request), ["a"])

    assert error.value.status_code == 502


def test_error_messages_do_not_leak_the_text() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "boom"}, request=request)

    with pytest.raises(EmbeddingError) as error:
        embed(handler, ["SECRET-CONTRAT"])

    assert "SECRET-CONTRAT" not in error.value.message
