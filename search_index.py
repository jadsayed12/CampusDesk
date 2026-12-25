"""Build and query the local PostgreSQL index for collection files."""

import json
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb
from read_pdf import CHUNK_OVERLAP, CHUNK_SIZE, EMBEDDING_MODEL, GuidePage, ollama_request
from source_readers import read_source


def embed(texts: list[str]) -> list[list[float]]:
    return ollama_request("embed", {"model": EMBEDDING_MODEL, "input": texts})["embeddings"]


def document_key(path: Path, document_id: str | None) -> str:
    return document_id or f"sample:{path.name}"


def document_revision(path: Path, title: str, department: str | None) -> str:
    stat = path.stat()
    revision = [stat.st_mtime_ns, stat.st_size, title, department, EMBEDDING_MODEL]
    if path.suffix.lower() == ".pdf":
        revision.extend(["pdf-v1", CHUNK_SIZE, CHUNK_OVERLAP])
    return json.dumps(revision)


def index_document(connection, key: str, path: Path, title: str, department: str | None) -> None:
    with connection.transaction():
        # Concurrent requests for the same document wait for the first index build.
        connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (key,))
        revision = document_revision(path, title, department)
        cached = connection.execute(
            "SELECT revision, embedding_model FROM documents WHERE id = %s", (key,),
        ).fetchone()
        if cached == (revision, EMBEDDING_MODEL):
            return

        pages = read_source(path)
        if not pages:
            raise ValueError("The document has no readable text.")
        connection.execute(
            """
            INSERT INTO documents (id, filename, title, department, metadata, embedding_model, revision)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (id) DO UPDATE SET filename = EXCLUDED.filename, title = EXCLUDED.title,
                department = EXCLUDED.department, metadata = EXCLUDED.metadata,
                embedding_model = EXCLUDED.embedding_model, revision = EXCLUDED.revision
            """,
            (key, path.name, title, department, Jsonb({"source_type": path.suffix[1:]}), EMBEDDING_MODEL, revision),
        )
        connection.execute("DELETE FROM document_pages WHERE document_id = %s", (key,))
        with connection.cursor() as cursor:
            for start in range(0, len(pages), 32):
                batch = pages[start:start + 32]
                vectors = embed([page.text for page in batch])
                cursor.executemany(
                    """INSERT INTO document_pages
                       (document_id, page_number, chunk_number, page_text, embedding, department)
                       VALUES (%s, %s, %s, %s, %s::vector, %s)""",
                    [(key, page.number, page.chunk_number, page.text, json.dumps(vector), page.department)
                     for page, vector in zip(batch, vectors, strict=True)],
                )


def find_collection_pages(
    database_url: str, question: str,
    documents: list[tuple[Path, str | None, str, str | None]],
    limit: int,
    *, department: str | None = None, is_admin: bool = False,
) -> list[GuidePage]:
    source_ids = {document_key(path, document_id): document_id for path, document_id, _, _ in documents}
    if not source_ids:
        return []
    with psycopg.connect(database_url, autocommit=True, connect_timeout=4) as connection:
        query_vector, = embed([question])
        rows = connection.execute(
            """
            SELECT d.id, d.filename, p.page_number, p.chunk_number, p.page_text
            FROM document_pages p JOIN documents d ON d.id = p.document_id
            JOIN indexing_jobs j ON j.document_id = d.id AND j.revision = d.revision
            WHERE d.id = ANY(%s) AND j.status = 'ready'
              AND (p.department IS NULL OR %s OR p.department = %s)
            ORDER BY p.embedding <=> %s::vector, d.filename, p.page_number, p.chunk_number, d.id
            LIMIT %s
            """,
            (list(source_ids), is_admin, department, json.dumps(query_vector), limit),
        ).fetchall()
    return [
        GuidePage(filename, number, page_text, source_ids[key], chunk_number=chunk)
        for key, filename, number, chunk, page_text in rows
    ]
