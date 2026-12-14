import asyncio
import os
import sqlite3
from collections.abc import Callable

import pytest

from app.db import SCHEMA
from app.services.retrieval import (
    Chunk,
    Passage,
    RetrievalService,
    SQLiteVectorStore,
    chunk_pages,
    clause_keywords,
    estimate_tokens,
    format_context,
    merge_passages,
    select_relevant,
    vector_literal,
)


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


@pytest.fixture
def db():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.executescript(SCHEMA)
    yield connection
    connection.close()


# --- D├®coupage ------------------------------------------------------------------------


def test_chunk_pages_respects_budget_and_keeps_pages() -> None:
    pages = ["Article 1 - " + "loyer " * 300, "Article 2 - " + "pr├®avis " * 300]

    chunks = chunk_pages(pages, 50)

    assert len(chunks) > 1
    assert chunks[0].page_start == 1
    assert chunks[-1].page_end == 2
    assert all(estimate_tokens(chunk.text) <= 50 for chunk in chunks)
    assert [chunk.index for chunk in chunks] == list(range(1, len(chunks) + 1))


def test_chunks_start_on_article_titles() -> None:
    pages = ["Article 1 - A\nArticle 2 - B\nArticle 3 - C"]

    chunks = chunk_pages(pages, 5)

    assert len(chunks) == 3
    assert all(chunk.text.startswith("Article") for chunk in chunks)


def test_clause_keywords_detects_article_and_clause_numbers() -> None:
    assert clause_keywords("Explique l'article 3 et la clause 12") == [
        "article 3",
        "clause 3",
        "article 12",
        "clause 12",
    ]
    assert clause_keywords("Explique la dur├®e") == []


# --- Store SQLite ---------------------------------------------------------------------


def _store(db: sqlite3.Connection) -> SQLiteVectorStore:
    return SQLiteVectorStore(db, model="fake", dimension=3)


def test_sqlite_store_ranks_and_filters(db) -> None:
    store = _store(db)
    chunks = [
        Chunk(1, 1, 1, "Article 1 - loyer"),
        Chunk(2, 2, 2, "Article 2 - pr├®avis"),
    ]
    store.replace_document_chunks(
        user_id=1, document_id=1, chunks=chunks, vectors=[[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]
    )

    ranked = store.search(
        user_id=1, document_id=1, query_vector=[1.0, 0.0, 0.0], top_k=5, min_score=0.0
    )
    assert [hit.chunk_index for hit in ranked] == [1, 2]
    assert ranked[0].score == pytest.approx(1.0)

    assert [
        hit.chunk_index
        for hit in store.search(
            user_id=1, document_id=1, query_vector=[1.0, 0.0, 0.0], top_k=5, min_score=0.9
        )
    ] == [1]
    assert store.search(
        user_id=2, document_id=1, query_vector=[1.0, 0.0, 0.0], top_k=5, min_score=0.0
    ) == []


def test_sqlite_store_is_idempotent_and_searches_lexically(db) -> None:
    store = _store(db)
    store.replace_document_chunks(
        user_id=1,
        document_id=1,
        chunks=[Chunk(1, 1, 1, "Article 1 - loyer"), Chunk(2, 1, 1, "Article 2 - pr├®avis")],
        vectors=[[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
    )
    store.replace_document_chunks(
        user_id=1,
        document_id=1,
        chunks=[Chunk(1, 1, 1, "Article 3 - caution")],
        vectors=[[1.0, 0.0, 0.0]],
    )

    assert store.has_chunks(user_id=1, document_id=1) is True
    assert store.has_chunks(user_id=2, document_id=1) is False
    assert len(store.search(
        user_id=1, document_id=1, query_vector=[1.0, 0.0, 0.0], top_k=5, min_score=0.0
    )) == 1

    hits = store.search_lexical(
        user_id=1, document_id=1, keywords=["article 3"], limit=5
    )
    assert [hit.chunk_index for hit in hits] == [1]
    assert hits[0].score == 1.0


def test_sqlite_store_ignores_other_models(db) -> None:
    store = _store(db)
    store.replace_document_chunks(
        user_id=1,
        document_id=1,
        chunks=[Chunk(1, 1, 1, "Article 1 - loyer")],
        vectors=[[1.0, 0.0, 0.0]],
    )

    other = SQLiteVectorStore(db, model="autre", dimension=3)
    assert other.has_chunks(user_id=1, document_id=1) is False
    assert other.search(
        user_id=1, document_id=1, query_vector=[1.0, 0.0, 0.0], top_k=5, min_score=0.0
    ) == []


# --- Service --------------------------------------------------------------------------


def test_service_indexes_and_retrieves(db) -> None:
    service = RetrievalService(FakeEmbedder(loyer_vector), _store(db))
    pages = ["Article 1 - Le bail dure trois ans.", "Article 3 - Le preneur paie le loyer."]

    async def run():
        count = await service.index_document(
            user_id=1, document_id=1, pages=pages, budget_tokens=16
        )
        hits = await service.retrieve(
            user_id=1,
            document_id=1,
            query="Comment payer le loyer ?",
            top_k=5,
            min_score=0.5,
        )
        return count, hits

    count, hits = asyncio.run(run())

    assert count > 0
    assert hits
    assert all("loyer" in hit.text.casefold() for hit in hits)


def test_service_ensure_indexed_is_lazy(db) -> None:
    store = _store(db)
    service = RetrievalService(FakeEmbedder(loyer_vector), store)
    pages = ["Article 1 - Le bail dure trois ans."]

    async def run():
        await service.ensure_indexed(user_id=1, document_id=1, pages=pages, budget_tokens=50)
        await service.ensure_indexed(user_id=1, document_id=1, pages=pages, budget_tokens=50)

    asyncio.run(run())

    assert store.has_chunks(user_id=1, document_id=1) is True


def test_retrieve_for_question_adds_article_references(db) -> None:
    service = RetrievalService(FakeEmbedder(zero_vector), _store(db))
    pages = ["Article 1 - Le bail dure trois ans.", "Article 3 - Le preneur paie le loyer."]

    async def run():
        await service.index_document(user_id=1, document_id=1, pages=pages, budget_tokens=16)
        return await service.retrieve_for_question(
            user_id=1,
            document_id=1,
            question="Explique la clause 3",
            top_k=5,
            min_score=0.5,
        )

    hits = asyncio.run(run())

    assert hits
    assert all("article 3" in hit.text.casefold() for hit in hits)
    assert all("bail" not in hit.text.casefold() for hit in hits)


# --- S├®lection et formatage -----------------------------------------------------------


def test_merge_passages_deduplicates_and_keeps_best_score() -> None:
    merged = merge_passages(
        [Passage(1, 1, 1, "x", 1.0)],
        [Passage(1, 1, 1, "x", 0.5), Passage(2, 2, 2, "y", 0.7)],
        top_k=5,
    )

    assert [passage.chunk_index for passage in merged] == [1, 2]
    assert merged[0].score == 1.0


def test_select_relevant_orders_by_document_and_budget() -> None:
    passages = [
        Passage(2, 2, 2, "B" * 50, 0.8),
        Passage(1, 1, 1, "A" * 50, 0.9),
    ]

    selected = select_relevant(passages, 200)

    assert [passage.chunk_index for passage in selected] == [1, 2]

    truncated = select_relevant([Passage(1, 1, 1, "A" * 100, 0.9)], 60)
    assert truncated[0].text == "A" * 60 + "ÔÇª"


def test_format_context_has_page_markers() -> None:
    context = format_context(
        [Passage(2, 2, 2, "Second", 0.8), Passage(1, 1, 1, "Premier", 0.9)],
        max_chars=200,
    )

    assert context == "[pages 1-1]\nPremier\n---\n[pages 2-2]\nSecond"
    assert format_context([], 200) == ""


def test_vector_literal_formats_pgvector() -> None:
    assert vector_literal([1.0, -0.5]) == "[1.0000000,-0.5000000]"


@pytest.mark.skipif(
    not os.environ.get("TEST_POSTGRES_DSN"),
    reason="TEST_POSTGRES_DSN non d├®fini (int├®gration pgvector ignor├®e)",
)
def test_pgvector_roundtrip() -> None:
    from app.services.retrieval import PgVectorStore

    store = PgVectorStore(os.environ["TEST_POSTGRES_DSN"], model="test-model", dimension=3)
    store.replace_document_chunks(
        user_id=1,
        document_id=99,
        chunks=[Chunk(1, 1, 1, "Article 1 - loyer")],
        vectors=[[1.0, 0.0, 0.0]],
    )

    hits = store.search(
        user_id=1, document_id=99, query_vector=[1.0, 0.0, 0.0], top_k=5, min_score=0.0
    )

    assert [hit.chunk_index for hit in hits] == [1]
