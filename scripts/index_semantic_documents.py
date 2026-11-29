"""Explicit ingest/publish job. Never run migrations or download models in chat."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path

from sqlalchemy import text

from backend import database
from backend.config import settings
from backend.semantic_rag import NAMESPACE, vector_sql
from semob_ai.rag.semantic import SemanticEncoder


async def migrate():
    script = Path(__file__).resolve().parents[1] / 'migrations/rag/001_semantic.sql'
    async with database.engine.begin() as connection:
        for statement in script.read_text().split(';'):
            if statement.strip():
                await connection.execute(text(statement))


async def ingest(root: Path, encoder: SemanticEncoder, source_dataset_id: str | None = None) -> dict:
    root = root.resolve(strict=True)
    files = sorted(path for path in root.rglob('*') if path.is_file() and path.suffix.lower() in {'.md', '.txt'})
    if not files or len(files) > 5000:
        raise ValueError('Use 1..5000 authorized institutional text documents')
    documents = []
    for path in files:
        if not path.resolve().is_relative_to(root) or path.stat().st_size > 2 * 1024 * 1024:
            raise ValueError('Document outside root or larger than 2 MB')
        raw = path.read_bytes()
        documents.append((path.relative_to(root).as_posix(), raw.decode('utf-8'), hashlib.sha256(raw).hexdigest()))
    version = hashlib.sha256(json.dumps([NAMESPACE, encoder.fingerprint, source_dataset_id,
        [(name, digest) for name, _, digest in documents], 'tokens-120-overlap-20:v1'], sort_keys=True).encode()).hexdigest()
    async with database.engine.connect() as connection:
        previous = (await connection.execute(text('SELECT corpus_id FROM rag.active WHERE namespace=:ns'), {'ns': NAMESPACE})).scalar_one_or_none()
        existing = (await connection.execute(text('SELECT id FROM rag.corpora WHERE id=:id AND encoder=:encoder'),
            {'id': version, 'encoder': encoder.fingerprint})).scalar_one_or_none()
        reuse = {}
        if previous and not existing:
            rows = (await connection.execute(text('''
                SELECT content_hash, embedding::text AS vector FROM rag.chunks
                JOIN rag.corpora ON rag.corpora.id=rag.chunks.corpus_id
                WHERE corpus_id=:id AND encoder=:encoder
            '''), {'id': previous, 'encoder': encoder.fingerprint})).mappings().all()
            reuse = {row['content_hash']: row['vector'] for row in rows}
    if existing is not None and existing == previous:
        return {'corpus_id': version, 'status': 'unchanged', 'embedded': 0}
    chunks = []
    encoded = 0
    if not existing:
        pending = []
        for source, content, _ in documents:
            for index, chunk in enumerate(encoder.chunks(content)):
                digest = hashlib.sha256(chunk.encode()).hexdigest()
                row = {'corpus': version, 'source': source, 'index': index, 'content': chunk, 'hash': digest}
                if digest in reuse:
                    row['embedding'] = reuse[digest]
                else:
                    pending.append(row)
                chunks.append(row)
        if not chunks or len(chunks) > 100000:
            raise ValueError('Invalid corpus size')
        for start in range(0, len(pending), 16):
            batch = pending[start:start + 16]
            vectors = await asyncio.to_thread(encoder.encode, [row['content'] for row in batch])
            for row, vector in zip(batch, vectors, strict=True):
                row['embedding'] = vector_sql(vector)
                encoded += 1
    async with database.engine.begin() as connection:
        await connection.execute(text("SELECT pg_advisory_xact_lock(hashtext('maua:rag:semob'))"))
        current = (await connection.execute(text('SELECT corpus_id FROM rag.active WHERE namespace=:ns'), {'ns': NAMESPACE})).scalar_one_or_none()
        if current != previous:
            raise ValueError('Corpus changed during ingest; retry without overwriting newer publication')
        if not existing:
            await connection.execute(text('INSERT INTO rag.corpora(id,namespace,encoder,source_dataset_id) VALUES(:id,:ns,:encoder,:source)'),
                {'id': version, 'ns': NAMESPACE, 'encoder': encoder.fingerprint, 'source': source_dataset_id})
            for start in range(0, len(chunks), 250):
                await connection.execute(text('''INSERT INTO rag.chunks(corpus_id,source,chunk_index,content,content_hash,embedding)
                    VALUES(:corpus,:source,:index,:content,:hash,CAST(:embedding AS vector))'''), chunks[start:start + 250])
        await connection.execute(text('INSERT INTO rag.active(namespace,corpus_id) VALUES(:ns,:id) ON CONFLICT(namespace) DO UPDATE SET corpus_id=excluded.corpus_id'),
            {'ns': NAMESPACE, 'id': version})
    return {'corpus_id': version, 'status': 'published', 'chunks': len(chunks), 'embedded': encoded}


async def run(args):
    if database.engine is None or database.engine.dialect.name != 'postgresql':
        raise ValueError('Configure a PostgreSQL development/staging DATABASE_URL first')
    try:
        if args.migrate:
            await migrate()
        result = await ingest(args.documents, SemanticEncoder(Path(settings.embedding_model_path)), args.source_dataset_id)
        print(json.dumps(result))
    finally:
        await database.close_database()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--documents', type=Path, default=Path('knowledge'))
    parser.add_argument('--migrate', action='store_true')
    parser.add_argument('--source-dataset-id', help='Authorized source manifest identifier, not an invented sync version')
    asyncio.run(run(parser.parse_args()))


if __name__ == '__main__':
    main()
