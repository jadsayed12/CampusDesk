import csv
import re
from collections.abc import Iterator
from io import BytesIO
from pathlib import Path
from uuid import UUID, uuid4

from pydantic import ValidationError
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from course_catalog import course_rows
from read_pdf import extract_pages
from schemas import DocumentMetadata
from services.accounts import ACCOUNTS, sessions


ROOT = Path(__file__).resolve().parents[1]
UPLOADS = ROOT / "uploads"
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_PDF_PAGES = 50


class DocumentError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


def metadata_path(path: Path) -> Path:
    return path.parent / "metadata.json"


def visible(meta: DocumentMetadata, username: str | None) -> bool:
    if meta.course_departments:
        return any(department_visible(department, username) for department in meta.course_departments)
    return department_visible(meta.department, username)


def department_visible(department: str | None, username: str | None) -> bool:
    role, account_department = ACCOUNTS.get(username, ("guest", None))
    return department is None or role == "admin" or account_department == department


def collection(username: str | None) -> Iterator[tuple[Path, str | None, DocumentMetadata]]:
    for path in sorted(ROOT.glob("*.pdf")):
        yield path, None, DocumentMetadata(title=path.stem.replace("-", " ").title())
    for path in sorted((UPLOADS / "catalog").glob("*/*")):
        if path.suffix not in {".pdf", ".csv"} or not path.is_file():
            continue
        try:
            meta = DocumentMetadata.model_validate_json(metadata_path(path).read_bytes())
        except (OSError, ValidationError):
            continue
        if path.suffix == ".csv" and not meta.course_departments:
            continue
        if visible(meta, username):
            yield path, path.parent.name, meta


def remove_single_uploads() -> None:
    single = UPLOADS / "single"
    if single.is_dir() and single.resolve() == single:
        for folder in single.iterdir():
            try:
                document_id = UUID(folder.name)
            except ValueError:
                continue
            if str(document_id) != folder.name or not folder.is_dir() or folder.resolve() != folder:
                continue
            for path in folder.iterdir():
                if path.is_file() and (path.suffix == ".pdf" or path.name in {"upload.part", "owner.txt"}):
                    path.unlink()
            if not any(folder.iterdir()):
                folder.rmdir()


def indexed_documents(username: str | None) -> list[tuple[Path, str | None, str, str | None]]:
    return [
        (path, document_id, meta.title, meta.department)
        for path, document_id, meta in collection(username)
    ]


def clean_upload_filename(filename: str) -> str:
    extension = filename[-4:].lower()
    filename = re.sub(r"[^\w.-]", "_", filename[:-4]).strip(".")[:100] or "document"
    # The generated directory prevents collisions. Prefix Windows device names too.
    reserved = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(10)), *(f"LPT{i}" for i in range(10))}
    if filename.split(".")[0].upper() in reserved:
        filename = f"document-{filename}"
    return filename + extension


def save_pdf(data: bytearray, filename: str, scope: str, metadata: DocumentMetadata, token: str | None) -> dict:
    if not data.startswith(b"%PDF-"):
        raise DocumentError(415, "Choose a PDF file.")

    try:
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted:
            raise DocumentError(422, "Choose a PDF without password protection.")
        if len(reader.pages) > MAX_PDF_PAGES:
            raise DocumentError(422, f"Choose a PDF with at most {MAX_PDF_PAGES} pages.")
        if not extract_pages(reader, filename):
            raise DocumentError(422, "This PDF has no readable text. Choose a text-based PDF.")
    except (PdfReadError, ValueError, RecursionError) as error:
        raise DocumentError(422, "CampusDesk could not read this PDF.") from error

    return save_upload(data, filename, scope, metadata, token)


def save_course_catalog(data: bytearray, filename: str, metadata: DocumentMetadata) -> dict:
    try:
        rows = course_rows(data, filename)
    except UnicodeDecodeError as error:
        raise DocumentError(422, "Save the course catalog as a UTF-8 CSV.") from error
    except (csv.Error, ValueError) as error:
        raise DocumentError(422, str(error)) from error
    metadata.course_departments = sorted({row.department for row in rows})
    return save_upload(data, filename, "catalog", metadata, None)


def save_upload(data: bytearray, filename: str, scope: str, metadata: DocumentMetadata, token: str | None) -> dict:
    document_id = str(uuid4())
    folder = UPLOADS / scope / document_id
    folder.mkdir(parents=True)
    pending = folder / "upload.part"
    try:
        pending.write_bytes(data)
        if scope == "catalog":
            (folder / "metadata.json").write_text(metadata.model_dump_json(), encoding="utf-8")
        else:
            (folder / "owner.txt").write_text(token or "", encoding="utf-8")
        pending.replace(folder / filename)
    finally:
        pending.unlink(missing_ok=True)
    return {"document_id": document_id, "filename": filename}


def single_pdf(document_id: UUID, token: str | None) -> Path:
    path = next((UPLOADS / "single" / str(document_id)).glob("*.pdf"), None)
    owner = path.parent / "owner.txt" if path is not None else None
    if token not in sessions or owner is None or not owner.is_file() or owner.read_text(encoding="utf-8") != token:
        raise DocumentError(404, "Selected PDF not found. Choose it again.")
    return path
