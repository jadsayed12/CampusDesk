"""Queue collection documents and run their indexing jobs in a separate process."""

import logging
from os import getenv
from pathlib import Path
from time import sleep

import psycopg

from search_index import document_key, document_revision, index_document


def lock_collection_job(connection, key: str) -> None:
    # Serialize queueing and deletion separately from the worker's index lock.
    connection.execute("SELECT pg_advisory_xact_lock(1, hashtext(%s))", (key,))


def queue_documents(database_url: str, documents) -> None:
    with psycopg.connect(database_url, connect_timeout=4) as connection:
        for path, document_id, title, department in documents:
            key = document_key(path, document_id)
            lock_collection_job(connection, key)
            try:
                revision = document_revision(path, title, department)
            except FileNotFoundError:
                continue
            connection.execute(
                """
                INSERT INTO indexing_jobs (document_id, file_path, title, department, revision, status)
                VALUES (%s, %s, %s, %s, %s, 'queued')
                ON CONFLICT (document_id) DO UPDATE
                SET file_path = EXCLUDED.file_path, title = EXCLUDED.title,
                    department = EXCLUDED.department, revision = EXCLUDED.revision,
                    status = 'queued', claimed_at = NULL, updated_at = now()
                WHERE indexing_jobs.revision IS DISTINCT FROM EXCLUDED.revision
                """,
                (key, str(path), title, department, revision),
            )


def job_statuses(database_url: str, keys: list[str]) -> dict[str, str]:
    with psycopg.connect(database_url, connect_timeout=4) as connection:
        return dict(connection.execute(
            "SELECT document_id, status FROM indexing_jobs WHERE document_id = ANY(%s)", (keys,),
        ).fetchall())


def process_next(connection) -> bool:
    # Claim one row without waiting for a job a different worker is handling.
    job = connection.execute(
        """
        UPDATE indexing_jobs SET status = 'processing', claimed_at = clock_timestamp(), updated_at = now()
        WHERE document_id = (
            SELECT document_id FROM indexing_jobs
            WHERE status = 'queued' OR (status = 'processing' AND claimed_at < now() - interval '5 minutes')
            ORDER BY updated_at, document_id LIMIT 1 FOR UPDATE SKIP LOCKED
        )
        RETURNING document_id, file_path, title, department, revision, claimed_at
        """
    ).fetchone()
    if job is None:
        return False

    key, file_path, title, department, revision, claimed_at = job
    claim = (key, claimed_at)
    try:
        with connection.transaction():
            current = connection.execute(
                """SELECT 1 FROM indexing_jobs WHERE document_id = %s
                   AND claimed_at = %s AND status = 'processing' FOR UPDATE""",
                claim,
            ).fetchone()
            if current is None:
                return True
            path = Path(file_path)
            index_document(connection, key, path, title, department)
            if document_revision(path, title, department) != revision:
                raise ValueError("The document changed after the job was queued.")
            connection.execute(
                """UPDATE indexing_jobs SET status = 'ready', claimed_at = NULL, updated_at = now()
                   WHERE document_id = %s AND claimed_at = %s""",
                claim,
            )
        logging.info("Indexed %s", key)
    except Exception:
        logging.exception("Indexing failed for %s", key)
        connection.execute(
            """UPDATE indexing_jobs SET status = 'failed', claimed_at = NULL, updated_at = now()
               WHERE document_id = %s AND claimed_at = %s""",
            claim,
        )
    return True


def main() -> None:
    database_url = getenv("CAMPUSDESK_DATABASE_URL")
    if not database_url:
        raise SystemExit("Set CAMPUSDESK_DATABASE_URL before starting the worker.")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.info("CampusDesk index worker is waiting for jobs.")
    try:
        while True:
            try:
                with psycopg.connect(database_url, autocommit=True, connect_timeout=4) as connection:
                    while True:
                        if not process_next(connection):
                            sleep(1)
            except psycopg.OperationalError:
                logging.warning("PostgreSQL is unavailable. Retrying in five seconds.")
                sleep(5)
    except KeyboardInterrupt:
        logging.info("Worker stopped.")


if __name__ == "__main__":
    main()
