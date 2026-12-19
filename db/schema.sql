BEGIN;

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS documents (
    id text PRIMARY KEY,
    filename text NOT NULL,
    title text NOT NULL,
    department text CHECK (department IN ('engineering', 'medicine')),
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb
        CHECK (jsonb_typeof(metadata) = 'object'),
    embedding_model text NOT NULL
);

CREATE TABLE IF NOT EXISTS document_pages (
    document_id text NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page_number integer NOT NULL CHECK (page_number > 0),
    page_text text NOT NULL,
    embedding vector(384) NOT NULL,
    PRIMARY KEY (document_id, page_number)
);

ALTER TABLE documents ADD COLUMN IF NOT EXISTS revision text;
ALTER TABLE document_pages ADD COLUMN IF NOT EXISTS department text
    CHECK (department IN ('engineering', 'medicine'));

CREATE TABLE IF NOT EXISTS indexing_jobs (
    document_id text PRIMARY KEY,
    file_path text NOT NULL,
    title text NOT NULL,
    department text CHECK (department IN ('engineering', 'medicine')),
    revision text NOT NULL,
    status text NOT NULL CHECK (status IN ('queued', 'processing', 'ready', 'failed')),
    claimed_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now()
);

COMMIT;
