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
    chunk_number integer NOT NULL DEFAULT 1 CHECK (chunk_number > 0),
    page_text text NOT NULL,
    embedding vector(384) NOT NULL,
    PRIMARY KEY (document_id, page_number, chunk_number)
);

-- Upgrade existing page rows in place. They remain passage 1 until reindexed.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = 'document_pages'::regclass
                   AND attname = 'chunk_number' AND NOT attisdropped) THEN
        ALTER TABLE document_pages ADD COLUMN chunk_number integer NOT NULL DEFAULT 1 CHECK (chunk_number > 0);
        ALTER TABLE document_pages DROP CONSTRAINT document_pages_pkey,
            ADD PRIMARY KEY (document_id, page_number, chunk_number);
    END IF;
END $$;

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
