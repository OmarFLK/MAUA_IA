CREATE EXTENSION IF NOT EXISTS vector;
CREATE SCHEMA IF NOT EXISTS rag;
CREATE TABLE IF NOT EXISTS rag.corpora (
    id text PRIMARY KEY,
    namespace text NOT NULL,
    encoder text NOT NULL,
    source_dataset_id text,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS rag.active (
    namespace text PRIMARY KEY,
    corpus_id text NOT NULL REFERENCES rag.corpora(id)
);
CREATE TABLE IF NOT EXISTS rag.chunks (
    corpus_id text NOT NULL REFERENCES rag.corpora(id),
    source text NOT NULL,
    chunk_index integer NOT NULL,
    content text NOT NULL,
    content_hash text NOT NULL,
    embedding vector(384) NOT NULL,
    search tsvector GENERATED ALWAYS AS (to_tsvector('portuguese'::regconfig, content)) STORED,
    PRIMARY KEY(corpus_id, source, chunk_index)
);
CREATE INDEX IF NOT EXISTS rag_chunks_lexical ON rag.chunks USING gin(search);
CREATE INDEX IF NOT EXISTS rag_chunks_corpus ON rag.chunks(corpus_id);
CREATE TABLE IF NOT EXISTS rag.schema_migrations (version integer PRIMARY KEY);
INSERT INTO rag.schema_migrations(version) VALUES(1) ON CONFLICT DO NOTHING;
