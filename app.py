from contextlib import asynccontextmanager
from os import getenv

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from index_worker import queue_documents
from routes import router
from services.accounts import create_demo_accounts, passwords, sessions
from services.documents import DocumentError, indexed_documents, remove_single_uploads


@asynccontextmanager
async def lifespan(app: FastAPI):
    remove_single_uploads()
    database_url = getenv("CAMPUSDESK_DATABASE_URL")
    if database_url:
        await run_in_threadpool(queue_documents, database_url, indexed_documents("admin"))
    create_demo_accounts()
    try:
        yield
    finally:
        sessions.clear()
        passwords.clear()
        remove_single_uploads()


app = FastAPI(title="CampusDesk", lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])


@app.exception_handler(DocumentError)
async def handle_document_error(request: Request, error: DocumentError):
    return JSONResponse({"detail": str(error)}, status_code=error.status_code)


@app.middleware("http")
async def no_cache(request: Request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


app.include_router(router)


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000)
