"""Read saved collection files into the common search representation."""

from pathlib import Path

from pypdf import PdfReader

from course_catalog import course_rows
from open_library import book_records
from read_pdf import GuidePage, extract_pages


def read_source(path: Path, document_id: str | None = None) -> list[GuidePage]:
    if path.suffix == ".csv":
        return course_rows(path.read_bytes(), path.name, document_id)
    if path.suffix == ".json":
        return book_records(path.read_bytes(), path.name, document_id)
    return extract_pages(PdfReader(path), path.name, document_id)
