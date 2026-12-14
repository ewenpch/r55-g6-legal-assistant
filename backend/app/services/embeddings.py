"""Embeddings locaux via Ollama (nomic-embed-text), et similarit├® cosinus.

Le texte n'est jamais envoy├® ├á un service externe : seul Ollama, lanc├® en local, calcule
les vecteurs. Les erreurs ne contiennent ni la cl├® ni le texte soumis.
"""

from __future__ import annotations

import math
from array import array
from typing import Protocol

import httpx

from app.config import Settings


class EmbeddingError(Exception):
    """Erreur d'embedding avec un message lisible et un code HTTP associ├®."""

    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class Embedder(Protocol):
    dimension: int
    model: str

    async def embed(self, texts: list[str]) -> list[list[float]]: ...


def normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0:
        return [0.0 for _ in vector]
    return [value / norm for value in vector]


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if len(a) != len(b):
        raise ValueError("Les vecteurs n'ont pas la m├¬me dimension.")
    norm_a = math.sqrt(sum(value * value for value in a))
    norm_b = math.sqrt(sum(value * value for value in b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    return dot / (norm_a * norm_b)


def to_blob(vector: list[float]) -> bytes:
    return array("f", vector).tobytes()


def from_blob(blob: bytes) -> list[float]:
    values = array("f")
    values.frombytes(blob)
    return values.tolist()


class OllamaEmbedder:
    """Appelle /api/embed (et /api/embeddings en repli) du serveur Ollama local."""

    def __init__(self, client: httpx.AsyncClient, settings: Settings) -> None:
        self.client = client
        self.base_url = settings.embedding_base_url.rstrip("/")
        self.model = settings.embedding_model
        self.dimension = settings.embedding_dim
        self.batch_size = max(1, settings.embedding_batch_size)
        self.timeout = settings.embedding_timeout

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            batch = texts[start : start + self.batch_size]
            vectors.extend(await self._embed_batch(batch))
        return vectors

    async def _embed_batch(self, texts: list[str]) -> list[list[float]]:
        try:
            response = await self.client.post(
                f"{self.base_url}/api/embed",
                json={"model": self.model, "input": texts},
                timeout=self.timeout,
            )
        except httpx.TimeoutException:
            raise EmbeddingError(
                "Le service d'embedding a mis trop de temps ├á r├®pondre. R├®essayez.", 504
            ) from None
        except httpx.HTTPError:
            raise EmbeddingError(
                "Impossible de joindre le service d'embedding (Ollama). V├®rifiez qu'il est lanc├®.",
                503,
            ) from None

        if response.status_code == 404:
            if self._is_missing_model(response):
                raise self._missing_model_error()
            return await self._embed_legacy(texts)
        if response.status_code >= 400:
            raise self._http_error(response)

        try:
            embeddings = response.json()["embeddings"]
        except (ValueError, KeyError, TypeError):
            raise EmbeddingError("R├®ponse inattendue du service d'embedding.") from None
        return self._validate(embeddings, len(texts))

    async def _embed_legacy(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            try:
                response = await self.client.post(
                    f"{self.base_url}/api/embeddings",
                    json={"model": self.model, "prompt": text},
                    timeout=self.timeout,
                )
            except httpx.TimeoutException:
                raise EmbeddingError(
                    "Le service d'embedding a mis trop de temps ├á r├®pondre. R├®essayez.", 504
                ) from None
            except httpx.HTTPError:
                raise EmbeddingError(
                    "Impossible de joindre le service d'embedding (Ollama)."
                    " V├®rifiez qu'il est lanc├®.",
                    503,
                ) from None
            if response.status_code == 404:
                raise self._missing_model_error()
            if response.status_code >= 400:
                raise self._http_error(response)
            try:
                vectors.append(response.json()["embedding"])
            except (ValueError, KeyError, TypeError):
                raise EmbeddingError("R├®ponse inattendue du service d'embedding.") from None
        return self._validate(vectors, len(texts))

    def _validate(self, embeddings: object, expected: int) -> list[list[float]]:
        if not isinstance(embeddings, list) or len(embeddings) != expected:
            raise EmbeddingError(
                "Le service d'embedding a renvoy├® un nombre de vecteurs inattendu."
            )
        vectors: list[list[float]] = []
        for vector in embeddings:
            if not isinstance(vector, list) or len(vector) != self.dimension:
                raise EmbeddingError(
                    f"Dimension d'embedding inattendue (attendu {self.dimension})."
                )
            vectors.append([float(value) for value in vector])
        return vectors

    def _is_missing_model(self, response: httpx.Response) -> bool:
        try:
            detail = str(response.json().get("error", "")).lower()
        except (ValueError, AttributeError):
            return False
        return "model" in detail and "not found" in detail

    def _missing_model_error(self) -> EmbeddingError:
        return EmbeddingError(
            "Le mod├¿le d'embedding n'est pas install├®."
            f" Lancez : ollama pull {self.model}",
            503,
        )

    def _http_error(self, response: httpx.Response) -> EmbeddingError:
        if response.status_code in (401, 403):
            return EmbeddingError("Le service d'embedding a refus├® la requ├¬te.", 502)
        return EmbeddingError(
            f"Le service d'embedding a renvoy├® une erreur ({response.status_code})."
        )
