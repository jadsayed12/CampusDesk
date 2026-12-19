from html import escape
from os import getenv
from secrets import token_urlsafe
from typing import Literal
from urllib.error import HTTPError, URLError
from uuid import UUID

import psycopg
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse
from starlette.concurrency import run_in_threadpool

from course_catalog import read_source
from index_worker import job_statuses, queue_documents
from schemas import DocumentMetadata, Login, Question
from search_index import document_key
from services import documents as documents_service
from services.accounts import ACCOUNTS, COOKIE, credentials_match, register_session, sessions
from services.answers import NoSearchablePages, build_answer
from services.documents import (
    ROOT, MAX_UPLOAD_BYTES, clean_upload_filename, collection, department_visible,
    save_course_catalog, save_pdf, single_pdf,
)


router = APIRouter()


def new_session(response: Response, username: str | None, token: str | None = None) -> None:
    token = register_session(username, token)
    response.set_cookie(COOKIE, token, httponly=True, samesite="strict")


@router.post("/session")
def sign_in(body: Login, request: Request, response: Response):
    if not credentials_match(body.username, body.password):
        raise HTTPException(401, "Check the demo username and password in the server terminal.")
    sessions.pop(request.cookies.get(COOKIE), None)
    new_session(response, body.username)
    return {"username": body.username}


@router.post("/sign-out")
def sign_out(request: Request, response: Response):
    sessions.pop(request.cookies.get(COOKIE), None)
    response.delete_cookie(COOKIE)
    return {"username": None}


def source_url(request: Request, filename: str, document_id: str | None, row: int | None = None) -> str:
    if document_id:
        path = str(request.app.url_path_for("uploaded_guide", document_id=document_id))
        return f"{path}?row={row}" if row is not None else path
    return str(request.app.url_path_for("guide", filename=filename))


@router.get("/collection")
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
                **meta.model_dump(exclude={"course_departments"}), "filename": path.name,
                "kind": path.suffix[1:], "url": source_url(request, path.name, document_id),
                "index_status": statuses.get(document_key(path, document_id), "queued") if database_url else None,
            }
            for path, document_id, meta in documents
        ],
    }


@router.get("/")
def home():
    return FileResponse(ROOT / "web" / "index.html", media_type="text/html")


@router.post("/uploads", status_code=201)
async def upload_document(
    request: Request, response: Response, filename: str, scope: Literal["collection", "single"],
    title: str = "", department: Literal["engineering", "medicine"] | None = None,
):
    token = request.cookies.get(COOKIE)
    if scope == "collection":
        if sessions.get(token) != "admin":
            raise HTTPException(403, "Sign in as admin to add a document to the collection.")
    is_csv = filename.lower().endswith(".csv")
    if is_csv and scope == "single":
        raise HTTPException(415, "Add CSV course catalogs to the collection.")
    media_type = "text/csv" if is_csv else "application/pdf"
    if request.headers.get("content-type") != media_type or not filename.lower().endswith((".pdf", ".csv")):
        raise HTTPException(415, "Choose a PDF or CSV file.")
    metadata = DocumentMetadata(title=title.strip()[:120] or filename[:120], department=None if is_csv else department)
    filename = clean_upload_filename(filename)

    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "Choose a file that is 10 MB or smaller.")
        data.extend(chunk)
    if scope == "single" and token not in sessions:
        response_token = token_urlsafe(32)
        result = await run_in_threadpool(save_pdf, data, filename, "single", metadata, response_token)
        new_session(response, None, response_token)
        return result
    storage = "catalog" if scope == "collection" else "single"
    if is_csv:
        result = await run_in_threadpool(save_course_catalog, data, filename, metadata)
    else:
        result = await run_in_threadpool(save_pdf, data, filename, storage, metadata, token)
    database_url = getenv("CAMPUSDESK_DATABASE_URL")
    if scope == "collection" and database_url:
        document_id = result["document_id"]
        path = documents_service.UPLOADS / storage / document_id / result["filename"]
        try:
            await run_in_threadpool(queue_documents, database_url, [
                (path, document_id, metadata.title, metadata.department),
            ])
        except psycopg.Error as error:
            raise HTTPException(503, "File saved. Restart CampusDesk once PostgreSQL is back to queue indexing.") from error
    return result


@router.post("/ask")
def ask(body: Question, request: Request):
    question = body.question.strip()
    if not question:
        raise HTTPException(422, "Enter a question about the campus guides.")

    token = request.cookies.get(COOKIE)
    try:
        answer, cited_pages = build_answer(question, body.document_id, token, getenv("CAMPUSDESK_DATABASE_URL"))
    except NoSearchablePages as error:
        raise HTTPException(503, "No searchable pages are ready. Check the Collection panel.") from error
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
        "answer": answer,
        "sources": [{
            "filename": page.filename,
            "kind": "csv" if page.filename.endswith(".csv") else "pdf",
            "page": page.number,
            "excerpt": page.text[:2500],
            "url": source_url(request, page.filename, page.document_id,
                              row=page.number if page.filename.endswith(".csv") else None),
        } for page in cited_pages],
    }


@router.get("/uploaded-guides/{document_id}")
def uploaded_guide(document_id: UUID, request: Request, row: int | None = None):
    token = request.cookies.get(COOKIE)
    username = sessions.get(token)
    for path, key, metadata in collection(username):
        if key != str(document_id):
            continue
        if path.suffix == ".pdf":
            return FileResponse(path, media_type="application/pdf")
        records = [
            record for record in read_source(path, key)
            if (row is None or record.number == row) and department_visible(record.department, username)
        ]
        if not records:
            break
        title = escape(metadata.title)
        entries = "".join(f"<li><h2>Row {record.number}</h2><pre>{escape(record.text)}</pre></li>" for record in records)
        return HTMLResponse(
            f'<!doctype html><html lang="en"><meta charset="utf-8"><title>{title}</title>'
            f"<main><h1>{title}</h1><ul>{entries}</ul></main></html>",
            headers={"Cache-Control": "private, no-store"},
        )
    return FileResponse(single_pdf(document_id, token), media_type="application/pdf")


@router.get("/guides/{filename}")
def guide(filename: str):
    path = ROOT / filename
    if path not in ROOT.glob("*.pdf") or not path.is_file():
        raise HTTPException(404, "Guide not found.")
    return FileResponse(path, media_type="application/pdf")
