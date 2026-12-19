"""Read course records and represent each row as a searchable passage."""

import csv
from io import StringIO
from pathlib import Path

from pypdf import PdfReader

from read_pdf import GuidePage, extract_pages


CSV_FIELDS = ("course_code", "course_name", "department", "prerequisite")


def course_rows(data: bytes | bytearray, filename: str, document_id: str | None = None) -> list[GuidePage]:
    reader = csv.DictReader(StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    fields = reader.fieldnames
    if fields is None or len(fields) != len(CSV_FIELDS) or set(fields) != set(CSV_FIELDS):
        raise ValueError("Use the CSV headers: " + ", ".join(CSV_FIELDS) + ".")

    rows = []
    codes = set()
    for number, record in enumerate(reader, start=2):
        if None in record or any(value is None or not value.strip() or len(value) > 300 for value in record.values()):
            raise ValueError(f"Row {number} must have four values of at most 300 characters.")
        code, name, department, prerequisite = (record[field].strip() for field in CSV_FIELDS)
        department = department.lower()
        if department not in {"engineering", "medicine"}:
            raise ValueError(f"Row {number} must use Engineering or Medicine as its department.")
        if code.casefold() in codes:
            raise ValueError(f"Row {number} repeats a course code.")
        if len(rows) == 100:
            raise ValueError("Upload a course catalog with at most 100 courses.")
        codes.add(code.casefold())
        rows.append(GuidePage(
            filename, number,
            f"Course code: {code}\nCourse name: {name}\nDepartment: {department.title()}\nPrerequisite: {prerequisite}",
            document_id, department,
        ))
    if not rows:
        raise ValueError("Add at least one course to the catalog.")
    return rows


def read_source(path: Path, document_id: str | None = None) -> list[GuidePage]:
    if path.suffix == ".csv":
        return course_rows(path.read_bytes(), path.name, document_id)
    return extract_pages(PdfReader(path), path.name, document_id)
