import re
from os import getenv
from secrets import compare_digest, token_urlsafe
from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import Path
from typing import Literal
from urllib.error import HTTPError, URLError
from uuid import UUID, uuid4

import uvicorn
import psycopg
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ValidationError
from pypdf import PdfReader
from pypdf.errors import PdfReadError
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from read_pdf import INSUFFICIENT, MODEL, GuidePage, extract_pages, ollama_request, rank_semantic
from search_index import document_key, find_collection_pages
from index_worker import job_statuses, queue_documents


ROOT = Path(__file__).resolve().parent
UPLOADS = ROOT / "uploads"
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_PDF_PAGES = 50
ANSWER_PAGE_LIMIT = 4
COOKIE = "campusdesk_session"
ACCOUNTS = {"admin": ("admin", None), "engineering": ("student", "engineering"), "medicine": ("student", "medicine")}
passwords: dict[str, str] = {}
sessions: dict[str, str | None] = {}


class DocumentMetadata(BaseModel):
    title: str = Field(max_length=120)
    department: Literal["engineering", "medicine"] | None = None


def metadata_path(path: Path) -> Path:
    return path.parent / "metadata.json"


def visible(meta: DocumentMetadata, username: str | None) -> bool:
    role, department = ACCOUNTS.get(username, ("guest", None))
    return meta.department is None or role == "admin" or department == meta.department


def collection(username: str | None):
    for path in sorted(ROOT.glob("*.pdf")):
        yield path, None, DocumentMetadata(title=path.stem.replace("-", " ").title())
    for path in sorted((UPLOADS / "catalog").glob("*/*.pdf")):
        try:
            meta = DocumentMetadata.model_validate_json(metadata_path(path).read_bytes())
        except (OSError, ValidationError):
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


@asynccontextmanager
async def lifespan(app: FastAPI):
    remove_single_uploads()
    database_url = getenv("CAMPUSDESK_DATABASE_URL")
    if database_url:
        await run_in_threadpool(queue_documents, database_url, [
            (path, document_id, meta.title, meta.department)
            for path, document_id, meta in collection("admin")
        ])
    passwords.update({username: token_urlsafe(12) for username in ACCOUNTS})
    print("CampusDesk local demo accounts (passwords reset on each restart):", flush=True)
    for username, password in passwords.items():
        print(f"  {username}: {password}", flush=True)
    try:
        yield
    finally:
        sessions.clear()
        passwords.clear()
        remove_single_uploads()


app = FastAPI(title="CampusDesk", lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])


@app.middleware("http")
async def no_cache(request: Request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


def new_session(response: Response, username: str | None) -> str:
    token = token_urlsafe(32)
    sessions[token] = username
    response.set_cookie(COOKIE, token, httponly=True, samesite="strict")
    return token


class Login(BaseModel):
    username: str = Field(max_length=30)
    password: str = Field(max_length=100)


@app.post("/session")
def sign_in(body: Login, request: Request, response: Response):
    expected = passwords.get(body.username)
    if expected is None or not compare_digest(body.password.encode(), expected.encode()):
        raise HTTPException(401, "Check the demo username and password in the server terminal.")
    sessions.pop(request.cookies.get(COOKIE), None)
    new_session(response, body.username)
    return {"username": body.username}


@app.post("/sign-out")
def sign_out(request: Request, response: Response):
    sessions.pop(request.cookies.get(COOKIE), None)
    response.delete_cookie(COOKIE)
    return {"username": None}


def source_url(filename: str, document_id: str | None) -> str:
    if document_id:
        return str(app.url_path_for("uploaded_guide", document_id=document_id))
    return str(app.url_path_for("guide", filename=filename))


@app.get("/collection")
def list_collection(request: Request):
    username = sessions.get(request.cookies.get(COOKIE))
    role, department = ACCOUNTS.get(username, ("guest", None))
    documents = list(collection(username))
    database_url = getenv("CAMPUSDESK_DATABASE_URL")
    statuses = {}
    if database_url:
        try:
            statuses = job_statuses(database_url, [document_key(path, key) for path, key, _ in documents])
        except psycopg.Error as error:
            raise HTTPException(503, "The indexing database is unavailable.") from error
    return {
        "username": username, "role": role, "department": department,
        "documents": [
            {
                **meta.model_dump(), "filename": path.name, "url": source_url(path.name, document_id),
                "index_status": statuses.get(document_key(path, document_id), "queued") if database_url else None,
            }
            for path, document_id, meta in documents
        ],
    }


class Question(BaseModel):
    question: str = Field(max_length=500)
    document_id: UUID | None = None


@app.get("/")
def home():
    return FileResponse(ROOT / "web" / "index.html", media_type="text/html")


def save_pdf(data: bytearray, filename: str, scope: str, metadata: DocumentMetadata, token: str | None) -> dict:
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
        if scope == "catalog":
            (folder / "metadata.json").write_text(metadata.model_dump_json(), encoding="utf-8")
        else:
            (folder / "owner.txt").write_text(token or "", encoding="utf-8")
        pending.replace(folder / filename)
    finally:
        pending.unlink(missing_ok=True)
    return {"document_id": document_id, "filename": filename}


@app.post("/uploads", status_code=201)
async def upload_pdf(
    request: Request, response: Response, filename: str, scope: Literal["collection", "single"],
    title: str = "", department: Literal["engineering", "medicine"] | None = None,
):
    token = request.cookies.get(COOKIE)
    if scope == "collection":
        if sessions.get(token) != "admin":
            raise HTTPException(403, "Sign in as admin to add a document to the collection.")
    metadata = DocumentMetadata(title=title.strip()[:120] or filename[:120], department=department)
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
    if scope == "single" and token not in sessions:
        response_token = token_urlsafe(32)
        result = await run_in_threadpool(save_pdf, data, f"{filename}.pdf", "single", metadata, response_token)
        sessions[response_token] = None
        response.set_cookie(COOKIE, response_token, httponly=True, samesite="strict")
        return result
    storage = "catalog" if scope == "collection" else "single"
    result = await run_in_threadpool(save_pdf, data, f"{filename}.pdf", storage, metadata, token)
    database_url = getenv("CAMPUSDESK_DATABASE_URL")
    if scope == "collection" and database_url:
        document_id = result["document_id"]
        path = UPLOADS / storage / document_id / result["filename"]
        try:
            await run_in_threadpool(queue_documents, database_url, [
                (path, document_id, metadata.title, metadata.department),
            ])
        except psycopg.Error as error:
            raise HTTPException(503, "PDF saved. Restart CampusDesk once PostgreSQL is back to queue indexing.") from error
    return result


def single_pdf(document_id: UUID, token: str | None) -> Path:
    path = next((UPLOADS / "single" / str(document_id)).glob("*.pdf"), None)
    owner = path.parent / "owner.txt" if path is not None else None
    if token not in sessions or owner is None or not owner.is_file() or owner.read_text(encoding="utf-8") != token:
        raise HTTPException(404, "Selected PDF not found. Choose it again.")
    return path


class CitedAnswer(BaseModel):
    answer: str
    source_ids: list[int]


class SearchPlan(BaseModel):
    topics: list[str] = Field(min_length=1, max_length=4)


def search_topics(question: str) -> list[str]:
    if not re.search(r"\band\b|\?\s*\S", question, flags=re.IGNORECASE):
        return [question]

    result = ollama_request("generate", {
        "model": MODEL,
        "system": (
            "Rewrite the input into short, standalone search questions in a JSON topics array. "
            "Do not answer the questions or invent details. Split only different subjects. "
            "Keep all requests about one subject together, including time, place, and a booking reference. "
            "Resolve phrases such as 'the booking reference' by repeating the subject they refer to. "
            "Preserve requests to compare subjects as a single question. "
            "Example input: When and where is the art class, and what's the booking reference? "
            "And what are the bus hours and cafeteria rules? "
            'Example output: {"topics":["When and where is the art class, and what is its booking reference?",'
            '"What are the bus hours?","What are the cafeteria rules?"]}.'
        ),
        "prompt": question,
        "format": SearchPlan.model_json_schema(),
        "stream": False,
        "options": {"temperature": 0},
    })
    plan = SearchPlan.model_validate_json(result["response"], strict=True)
    return [topic.strip() for topic in plan.topics if topic.strip()] or [question]


def answer_from_pages(question: str, pages: list[GuidePage]) -> tuple[str, list[GuidePage]]:
    excerpts = "\n\n".join(
        f"Source {number} ({page.source}):\n{page.text[:2500]}"
        for number, page in enumerate(pages, start=1)
    )
    result = ollama_request("generate", {
        "model": MODEL,
        "system": (
            "Use the numbered sources only as evidence. Answer each part of the question briefly. "
            "Leave out facts that do not directly answer the question. "
            "Look across the sources for each part. If a part is unsupported, say so. "
            "Return JSON with answer and source_ids. Include each source number that supports a fact in the answer. "
            f"If none of the sources answer the question, say '{INSUFFICIENT}' and use an empty source_ids list."
        ),
        "prompt": f"{excerpts}\n\nQuestion: {question}",
        "format": CitedAnswer.model_json_schema(),
        "stream": False,
        "options": {"temperature": 0, "num_ctx": 8192},
    })
    reply = CitedAnswer.model_validate_json(result["response"], strict=True)
    if any(not 1 <= number <= len(pages) for number in reply.source_ids):
        raise ValueError("Ollama returned an unknown source number.")
    cited_pages = [pages[number - 1] for number in dict.fromkeys(reply.source_ids)]
    if not cited_pages or not reply.answer.strip():
        return INSUFFICIENT, []
    return reply.answer.strip(), cited_pages


@app.post("/ask")
def ask(body: Question, request: Request):
    question = body.question.strip()
    if not question:
        raise HTTPException(422, "Enter a question about the campus guides.")

    token = request.cookies.get(COOKIE)
    try:
        topics = search_topics(question)
        page_limit = ANSWER_PAGE_LIMIT if len(topics) == 1 else 2
        database_url = getenv("CAMPUSDESK_DATABASE_URL")
        if body.document_id is None and database_url:
            documents = [
                (path, document_id, meta.title, meta.department)
                for path, document_id, meta in collection(sessions.get(token))
            ]
        else:
            if body.document_id is not None:
                path = single_pdf(body.document_id, token)
                sources = [(path, path.parent.name)]
            else:
                sources = [(path, key) for path, key, _ in collection(sessions.get(token))]
            pages = [
                page for path, key in sources
                for page in extract_pages(PdfReader(path), path.name, key)
            ]

        answers = []
        cited_pages = {}
        for topic in topics:
            if body.document_id is None and database_url:
                matches = find_collection_pages(database_url, topic, documents, page_limit)
            else:
                matches = [page for _, page in rank_semantic(topic, pages)[:page_limit]] if pages else []
            if not matches:
                raise HTTPException(503, "No searchable pages are ready. Check the Collection panel.")
            answer, citations = answer_from_pages(topic, matches)
            if len(topics) > 1 and not citations:
                answer = f"{topic.strip()}\n{answer}"
            answers.append(answer)
            for page in citations:
                cited_pages[(page.document_id, page.filename, page.number)] = page
    except psycopg.Error as error:
        raise HTTPException(503, "Check that the CampusDesk database is running and its schema is installed.") from error
    except HTTPError as error:
        if error.code == 404:
            raise HTTPException(503, "Install the two Ollama models listed in the README.") from error
        raise HTTPException(502, "Ollama could not answer the question. Try again.") from error
    except (URLError, TimeoutError) as error:
        raise HTTPException(503, "Check that Ollama is running locally, then try again.") from error
    except (KeyError, ValueError) as error:
        raise HTTPException(502, "Ollama returned an invalid answer or source list. Try again.") from error

    return {
        "answer": "\n\n".join(answers),
        "sources": [{
            "filename": page.filename,
            "page": page.number,
            "excerpt": page.text[:2500],
            "url": source_url(page.filename, page.document_id),
        } for page in cited_pages.values()],
    }


@app.get("/uploaded-guides/{document_id}")
def uploaded_guide(document_id: UUID, request: Request):
    token = request.cookies.get(COOKIE)
    path = next((path for path, key, _ in collection(sessions.get(token)) if key == str(document_id)), None)
    if path is None:
        path = single_pdf(document_id, token)
    return FileResponse(path, media_type="application/pdf")


@app.get("/guides/{filename}")
def guide(filename: str):
    path = ROOT / filename
    if path not in ROOT.glob("*.pdf") or not path.is_file():
        raise HTTPException(404, "Guide not found.")
    return FileResponse(path, media_type="application/pdf")


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000)
