import pymupdf
import pytest

from app.services.chunking import (
    CHUNK_OVERLAP_CHARS,
    MAX_CHUNK_CHARS,
    ExtractedPage,
    PdfExtractionError,
    chunk_pages,
    chunk_pdf,
    extract_pdf_pages,
)


def make_pdf() -> bytes:
    document = pymupdf.open()
    first = document.new_page()
    first.insert_text((72, 72), "Article 1 - Duree")
    first.insert_text((72, 92), "Le bail dure trois ans.")
    first.insert_text((72, 132), "Article 2 - Loyer")
    first.insert_text((72, 152), "Le loyer est de 750 euros.")
    second = document.new_page()
    second.insert_text((72, 72), "Article 3 - Preavis")
    second.insert_text((72, 92), "Le preavis est de trois mois.")
    data = document.tobytes()
    document.close()
    return data


def test_extracts_pdf_page_by_page_with_document_offsets() -> None:
    pages = extract_pdf_pages(make_pdf())

    assert len(pages) == 2
    assert pages[0].number == 1
    assert "750 euros" in pages[0].text
    assert "Preavis" not in pages[0].text
    assert "Preavis" in pages[1].text
    assert pages[0].document_start == 0
    assert pages[1].document_start == pages[0].document_end + 2


def test_rejects_non_pdf_data() -> None:
    with pytest.raises(PdfExtractionError, match="n'est pas un PDF"):
        extract_pdf_pages(b"pas un pdf")


def test_chunks_articles_without_crossing_pages() -> None:
    chunks = chunk_pdf(make_pdf(), document_id=7, source="bail.pdf")

    assert len(chunks) == 3
    assert [chunk.page for chunk in chunks] == [1, 1, 2]
    assert chunks[0].id == "document-7-page-1-chunk-1"
    assert chunks[2].id == "document-7-page-2-chunk-3"
    assert all("Preavis" not in chunk.text for chunk in chunks[:2])


def test_offsets_reconstruct_exact_chunk_text() -> None:
    pages = extract_pdf_pages(make_pdf())
    chunks = chunk_pages(pages, document_id=12, source="contrat.pdf")

    for chunk in chunks:
        page = pages[chunk.page - 1]
        assert page.text[chunk.page_start : chunk.page_end] == chunk.text
        assert chunk.document_start == page.document_start + chunk.page_start
        assert chunk.document_end == page.document_start + chunk.page_end


def test_long_text_is_bounded_and_overlapped() -> None:
    text = "A" * (MAX_CHUNK_CHARS * 2)
    page = ExtractedPage(number=1, text=text, document_start=0, document_end=len(text))

    chunks = chunk_pages([page], document_id=1, source="long.pdf")

    assert len(chunks) >= 2
    assert all(len(chunk.text) <= MAX_CHUNK_CHARS for chunk in chunks)
    assert chunks[1].page_start == chunks[0].page_end - CHUNK_OVERLAP_CHARS


def test_chunk_record_is_ready_for_persistence() -> None:
    chunk = chunk_pdf(make_pdf(), document_id=5, source="bail.pdf")[0]
    record = chunk.as_record()

    assert record["document_id"] == 5
    assert record["source"] == "bail.pdf"
    assert record["page_start"] < record["page_end"]
    assert set(record) == {
        "id",
        "document_id",
        "source",
        "page",
        "position",
        "text",
        "page_start",
        "page_end",
        "document_start",
        "document_end",
    }
