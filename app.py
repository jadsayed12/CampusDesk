import re
from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import Path
from typing import Literal
from urllib.error import HTTPError, URLError
from uuid import UUID, uuid4

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from pypdf import PdfReader
from pypdf.errors import PdfReadError
from starlette.concurrency import run_in_threadpool

from read_pdf import extract_pages, generate_answer, rank_semantic, read_pages


ROOT = Path(__file__).resolve().parent
UPLOADS = ROOT / "uploads"
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_PDF_PAGES = 50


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
                if path.is_file() and (path.suffix == ".pdf" or path.name == "upload.part"):
                    path.unlink()
            if not any(folder.iterdir()):
                folder.rmdir()


@asynccontextmanager
async def lifespan(app: FastAPI):
    remove_single_uploads()
    try:
        yield
    finally:
        remove_single_uploads()


app = FastAPI(title="CampusDesk", lifespan=lifespan)


class Question(BaseModel):
    question: str = Field(max_length=500)
    document_id: UUID | None = None


@app.get("/")
def home():
    return FileResponse(ROOT / "web" / "index.html", media_type="text/html")


def save_pdf(data: bytearray, filename: str, scope: str) -> dict:
    if not data.startswith(b"%PDF-"):
        raise HTTPException(415, "Choose a PDF file.")

    try:
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted:
            raise HTTPException(422, "Choose a PDF without password protection.")
        if len(reader.pages) > MAX_PDF_PAGES:
            raise HTTPException(422, f"Choose a PDF with at most {MAX_PDF_PAGES} pages.")
        if not extract_pages(reader, filename):
            raise HTTPException(422, "This PDF has no readable text. Choose a text-based PDF.")
    except (PdfReadError, ValueError, RecursionError) as error:
        raise HTTPException(422, "CampusDesk could not read this PDF.") from error

    document_id = str(uuid4())
    folder = UPLOADS / scope / document_id
    folder.mkdir(parents=True)
    pending = folder / "upload.part"
    try:
        pending.write_bytes(data)
        pending.replace(folder / filename)
    finally:
        pending.unlink(missing_ok=True)
    return {"document_id": document_id, "filename": filename}


@app.post("/uploads", status_code=201)
async def upload_pdf(request: Request, filename: str, scope: Literal["collection", "single"]):
    if request.headers.get("content-type") != "application/pdf" or not filename.lower().endswith(".pdf"):
        raise HTTPException(415, "Choose a PDF file.")
    filename = re.sub(r"[^\w.-]", "_", filename[:-4]).strip(".")[:100] or "document"
    # The generated directory prevents collisions. Prefix Windows device names too.
    if filename.split(".")[0].upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(10)), *(f"LPT{i}" for i in range(10))}:
        filename = f"document-{filename}"

    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "Choose a PDF that is 10 MB or smaller.")
        data.extend(chunk)
    return await run_in_threadpool(save_pdf, data, f"{filename}.pdf", scope)


def single_pdf(document_id: UUID) -> Path:
    path = next((UPLOADS / "single" / str(document_id)).glob("*.pdf"), None)
    if path is None:
        raise HTTPException(404, "Selected PDF not found. Choose it again.")
    return path


@app.post("/ask")
def ask(body: Question):
    question = body.question.strip()
    if not question:
        raise HTTPException(422, "Enter a question about the campus guides.")

    if body.document_id is not None:
        path = single_pdf(body.document_id)
        pages = extract_pages(PdfReader(path), path.name, path.parent.name)
    else:
        pages = read_pages()
        for path in sorted((UPLOADS / "collection").glob("*/*.pdf")):
            pages.extend(extract_pages(PdfReader(path), path.name, path.parent.name))
    if not pages:
        raise HTTPException(503, "No readable campus guides are available.")

    try:
        _, page = rank_semantic(question, pages)[0]
        answer = generate_answer(question, page.text)
    except HTTPError as error:
        if error.code == 404:
            raise HTTPException(503, "Install the two Ollama models listed in the README.") from error
        raise HTTPException(502, "Ollama could not answer the question. Try again.") from error
    except (URLError, TimeoutError) as error:
        raise HTTPException(503, "Check that Ollama is running locally, then try again.") from error

    return {
        "answer": answer,
        "source": {
            "filename": page.filename,
            "page": page.number,
            "excerpt": page.text,
            "url": str(app.url_path_for("uploaded_guide", document_id=page.document_id))
            if page.document_id else str(app.url_path_for("guide", filename=page.filename)),
        },
    }


@app.get("/uploaded-guides/{document_id}")
def uploaded_guide(document_id: UUID):
    path = next((UPLOADS / "collection" / str(document_id)).glob("*.pdf"), None)
    if path is None:
        path = single_pdf(document_id)
    return FileResponse(path, media_type="application/pdf")


@app.get("/guides/{filename}")
def guide(filename: str):
    path = ROOT / filename
    if path not in ROOT.glob("*.pdf") or not path.is_file():
        raise HTTPException(404, "Guide not found.")
    return FileResponse(path, media_type="application/pdf")


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000)
