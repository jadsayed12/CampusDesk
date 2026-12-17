"""Build and query the local PostgreSQL index for collection PDFs."""

import json
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb
from pypdf import PdfReader

from read_pdf import EMBEDDING_MODEL, GuidePage, extract_pages, ollama_request


def embed(texts: list[str]) -> list[list[float]]:
    return ollama_request("embed", {"model": EMBEDDING_MODEL, "input": texts})["embeddings"]


def index_pdf(connection, key: str, path: Path, title: str, department: str | None) -> None:
    with connection.transaction():
        # Concurrent requests for the same document wait for the first index build.
        connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (key,))
        stat = path.stat()
        revision = json.dumps([stat.st_mtime_ns, stat.st_size, title, department])
        cached = connection.execute(
            "SELECT revision, embedding_model FROM documents WHERE id = %s", (key,),
        ).fetchone()
        if cached == (revision, EMBEDDING_MODEL):
            return

        pages = extract_pages(PdfReader(path), path.name)
        vectors = embed([page.text for page in pages]) if pages else []
        connection.execute(
            """
            INSERT INTO documents (id, filename, title, department, metadata, embedding_model, revision)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (id) DO UPDATE SET filename = EXCLUDED.filename, title = EXCLUDED.title,
                department = EXCLUDED.department, metadata = EXCLUDED.metadata,
                embedding_model = EXCLUDED.embedding_model, revision = EXCLUDED.revision
            """,
            (key, path.name, title, department, Jsonb({"source_type": "pdf"}), EMBEDDING_MODEL, revision),
        )
        connection.execute("DELETE FROM document_pages WHERE document_id = %s", (key,))
        with connection.cursor() as cursor:
            cursor.executemany(
                """INSERT INTO document_pages (document_id, page_number, page_text, embedding)
                   VALUES (%s, %s, %s, %s::vector)""",
                [(key, page.number, page.text, json.dumps(vector)) for page, vector in zip(pages, vectors, strict=True)],
            )


def find_collection_pages(
    database_url: str, question: str,
    documents: list[tuple[Path, str | None, str, str | None]],
    limit: int,
) -> list[GuidePage]:
    source_ids = {}
    with psycopg.connect(database_url, autocommit=True, connect_timeout=4) as connection:
        for path, document_id, title, department in documents:
            key = document_id or f"sample:{path.name}"
            index_pdf(connection, key, path, title, department)
            source_ids[key] = document_id

        if not source_ids:
            return []
        query_vector, = embed([question])
        rows = connection.execute(
            """
            SELECT d.id, d.filename, p.page_number, p.page_text
            FROM document_pages p JOIN documents d ON d.id = p.document_id
            WHERE d.id = ANY(%s)
            ORDER BY p.embedding <=> %s::vector, d.filename, p.page_number, d.id
            LIMIT %s
            """,
            (list(source_ids), json.dumps(query_vector), limit),
        ).fetchall()
    return [
        GuidePage(filename, number, page_text, source_ids[key])
        for key, filename, number, page_text in rows
    ]
