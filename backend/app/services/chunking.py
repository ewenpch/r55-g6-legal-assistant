"""Extraction PDF et découpage déterministe, indépendants du stockage et du RAG."""

import re
from dataclasses import asdict, dataclass
from typing import Any

import pymupdf

MAX_CHUNK_CHARS = 1_200
CHUNK_OVERLAP_CHARS = 160

_HEADING_RE = re.compile(
    r"(?im)^(?:article|clause|chapitre|section|titre)\s+"
    r"[\divxlcdm]+(?:\s*[-:–—.]|\b)"
)
_BREAK_RE = re.compile(r"(?:\n\s*\n|(?<=[.!?;:])\s+)")


class PdfExtractionError(ValueError):
    """Le fichier ne peut pas être transformé en pages textuelles."""


@dataclass(frozen=True)
class ExtractedPage:
    """Texte normalisé d'une page et sa position dans le document normalisé."""

    number: int
    text: str
    document_start: int
    document_end: int


@dataclass(frozen=True)
class Chunk:
    """Passage avec métadonnées, prêt à être persisté par un autre composant."""

    id: str
    document_id: int
    source: str
    page: int
    position: int
    text: str
    page_start: int
    page_end: int
    document_start: int
    document_end: int

    def as_record(self) -> dict[str, Any]:
        """Retourne uniquement des valeurs simples, adaptées à SQLite/PostgreSQL."""
        return asdict(self)


def _normalise_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def extract_pdf_pages(data: bytes) -> list[ExtractedPage]:
    """Extrait et normalise chaque page sans fusionner leurs contenus."""
    if not data.startswith(b"%PDF"):
        raise PdfExtractionError("Le fichier fourni n'est pas un PDF.")
    try:
        document = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise PdfExtractionError("Le PDF est illisible ou corrompu.") from exc

    pages: list[ExtractedPage] = []
    cursor = 0
    try:
        if document.needs_pass:
            raise PdfExtractionError("Le PDF est protégé par un mot de passe.")
        for number, pdf_page in enumerate(document, start=1):
            text = _normalise_text(pdf_page.get_text())
            pages.append(
                ExtractedPage(
                    number=number,
                    text=text,
                    document_start=cursor,
                    document_end=cursor + len(text),
                )
            )
            cursor += len(text) + 2  # équivaut au séparateur entre deux pages
    finally:
        document.close()
    return pages


def _trim_span(text: str, start: int, end: int) -> tuple[int, int]:
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return start, end


def _section_spans(text: str) -> list[tuple[int, int]]:
    headings = [match.start() for match in _HEADING_RE.finditer(text)]
    if headings:
        starts = ([0] if headings[0] else []) + headings
        return [
            _trim_span(text, start, starts[index + 1] if index + 1 < len(starts) else len(text))
            for index, start in enumerate(starts)
        ]

    spans: list[tuple[int, int]] = []
    start = 0
    for match in re.finditer(r"\n\s*\n", text):
        span = _trim_span(text, start, match.start())
        if span[0] < span[1]:
            spans.append(span)
        start = match.end()
    final = _trim_span(text, start, len(text))
    if final[0] < final[1]:
        spans.append(final)
    return spans


def _split_long_span(text: str, start: int, end: int) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    current = start
    while end - current > MAX_CHUNK_CHARS:
        limit = current + MAX_CHUNK_CHARS
        breaks = [match.end() for match in _BREAK_RE.finditer(text, current, limit)]
        cut = breaks[-1] if breaks and breaks[-1] > current else limit
        chunk_span = _trim_span(text, current, cut)
        spans.append(chunk_span)
        next_start = max(start, cut - CHUNK_OVERLAP_CHARS)
        current = _trim_span(text, next_start, end)[0]
        if current >= cut:  # garde-fou pour les textes atypiques
            current = cut
    final = _trim_span(text, current, end)
    if final[0] < final[1]:
        spans.append(final)
    return spans


def chunk_pages(
    pages: list[ExtractedPage], document_id: int, source: str
) -> list[Chunk]:
    """Découpe par page puis par structure, avec offsets dans la page et le document."""
    chunks: list[Chunk] = []
    position = 0
    for page in pages:
        if not page.text:
            continue
        for section_start, section_end in _section_spans(page.text):
            for start, end in _split_long_span(page.text, section_start, section_end):
                position += 1
                chunks.append(
                    Chunk(
                        id=f"document-{document_id}-page-{page.number}-chunk-{position}",
                        document_id=document_id,
                        source=source,
                        page=page.number,
                        position=position,
                        text=page.text[start:end],
                        page_start=start,
                        page_end=end,
                        document_start=page.document_start + start,
                        document_end=page.document_start + end,
                    )
                )
    return chunks


def chunk_pdf(data: bytes, document_id: int, source: str) -> list[Chunk]:
    """Point d'entrée complet : PDF brut vers enregistrements de chunks."""
    return chunk_pages(extract_pdf_pages(data), document_id, source)
