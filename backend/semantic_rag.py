"""Versioned shared SEMOB knowledge; general chat never enters this retriever."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import text

from backend import database
from backend.cache import get_cache
from backend.config import settings
from semob_ai.rag import LocalRagIndex
from semob_ai.rag.index import RetrievedChunk
from semob_ai.rag.semantic import SemanticEncoder, DIMENSIONS

logger = logging.getLogger(__name__)
NAMESPACE = 'semob'
_encoder: SemanticEncoder | None = None
_inflight: dict[str, asyncio.Task] = {}
_preparation: tuple[SemanticEncoder, asyncio.Task] | None = None


def encoder() -> SemanticEncoder:
    global _encoder
    if _encoder is None:
        _encoder = SemanticEncoder(Path(settings.embedding_model_path))
    return _encoder


def vector_sql(values: list[float]) -> str:
    import math
    if len(values) != DIMENSIONS or not all(isinstance(value, (int, float)) and math.isfinite(value) for value in values):
        raise ValueError('Invalid embedding dimensions/values')
    return '[' + ','.join(str(float(value)) for value in values) + ']'


async def active_corpus() -> dict | None:
    if database.engine is None:
        return None
    async with database.engine.connect() as connection:
        result = await connection.execute(text('''
            SELECT c.id, c.encoder, c.source_dataset_id FROM rag.active a
            JOIN rag.corpora c ON c.id=a.corpus_id
            WHERE a.namespace=:namespace AND c.namespace=:namespace
        '''), {'namespace': NAMESPACE})
        row = result.mappings().first()
        return dict(row) if row else None


async def rag_available() -> bool:
    global _preparation
    if settings.rag_backend == 'local':
        return settings.semob_rag_file.is_file()
    try:
        corpus = await active_corpus()
        if not corpus:
            return False
        current = encoder()
        if corpus['encoder'] != current.fingerprint:
            return False
        if not current.ready:
            # Coalesce healthchecks and keep checksum/runtime work off the loop.
            # Failed preparation stays unavailable until model replacement/restart.
            if _preparation is None or _preparation[0] is not current:
                task = asyncio.create_task(asyncio.to_thread(current.prepare))
                task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
                _preparation = (current, task)
            await asyncio.shield(_preparation[1])
        return current.ready
    except Exception:
        return False


def fuse(semantic: list[dict], lexical: list[dict], limit: int) -> list[RetrievedChunk]:
    scores: dict[tuple[str, int], float] = {}
    rows = {}
    semantic_order = {(row['source'], row['chunk_index']): rank for rank, row in enumerate(semantic)}
    for ranking in (semantic, lexical):
        for rank, row in enumerate(ranking, 1):
            key = (row['source'], row['chunk_index'])
            scores[key] = scores.get(key, 0) + 1 / (60 + rank)
            rows[key] = row
    result = []
    per_source: dict[str, int] = {}
    for key in sorted(scores, key=lambda item: (-scores[item], semantic_order.get(item, 1000000), item)):
        if per_source.get(key[0], 0) >= 2:
            continue
        row = rows[key]
        result.append(RetrievedChunk(key[0], key[1], row['content'], scores[key]))
        per_source[key[0]] = per_source.get(key[0], 0) + 1
        if len(result) == limit:
            break
    return result


async def _search(question: str, corpus: dict, limit: int) -> list[RetrievedChunk]:
    cache = get_cache()
    embedding_key = cache.key('embedding', [corpus['encoder'], question])
    values = await cache.get(embedding_key)
    try:
        serialized = vector_sql(values)
    except (ValueError, TypeError):
        values = (await asyncio.to_thread(encoder().encode, [question]))[0]
        serialized = vector_sql(values)
        await cache.set(embedding_key, values, ttl=3600)
    params = {'corpus': corpus['id'], 'embedding': serialized, 'query': question, 'candidates': 24}
    # A corpus belongs to the institution-wide SEMOB scope, not to a user.
    # Private/user-uploaded documents are deliberately not accepted by ingestion.
    async with database.engine.connect() as connection:
        semantic = (await connection.execute(text('''
            SELECT source,chunk_index,content FROM rag.chunks
            WHERE corpus_id=:corpus
            ORDER BY embedding <=> CAST(:embedding AS vector),source,chunk_index LIMIT :candidates
        '''), params)).mappings().all()
        lexical = (await connection.execute(text('''
            SELECT source,chunk_index,content FROM rag.chunks
            WHERE corpus_id=:corpus AND search @@ websearch_to_tsquery('portuguese', :query)
            ORDER BY ts_rank_cd(search,websearch_to_tsquery('portuguese', :query)) DESC,source,chunk_index
            LIMIT :candidates
        '''), params)).mappings().all()
    return fuse(list(semantic), list(lexical), limit)


async def retrieve_chunks(question: str, limit: int = 4, local_database: Path | None = None) -> list[RetrievedChunk]:
    if settings.rag_backend == 'local':
        # Existing semantics preserved; blocking SQLite work leaves the event loop.
        path = local_database or settings.semob_rag_file
        if not path.is_file():
            raise HTTPException(503, 'A base de conhecimento está temporariamente indisponível.')
        return await asyncio.to_thread(LocalRagIndex(path).search, question, limit)
    try:
        corpus = await active_corpus()  # Never cache the publication pointer.
        if not corpus or corpus['encoder'] != encoder().fingerprint:
            raise ValueError('Corpus and encoder are not aligned')
        limit = max(1, min(limit, 8))
        cache = get_cache()
        key = cache.key('retrieval', [NAMESPACE, corpus['id'], corpus['encoder'], question, limit, 'rrf-v2-semantic-ties'])
        cached = await cache.get(key)
        if isinstance(cached, list):
            try:
                if len(cached) > limit or any(not isinstance(item, dict) or
                    not isinstance(item.get('source'), str) or not isinstance(item.get('text'), str) or
                    not isinstance(item.get('chunk_index'), int) or not isinstance(item.get('score'), (int, float))
                    for item in cached):
                    raise ValueError('Invalid cached chunks')
                return [RetrievedChunk(**item) for item in cached]
            except (TypeError, ValueError):
                pass
        if key in _inflight:
            return await asyncio.shield(_inflight[key])

        async def compute():
            result = await _search(question, corpus, limit)
            await cache.set(key, [asdict(item) for item in result])
            return result

        if len(_inflight) >= 32:
            raise HTTPException(429, 'Busca ocupada. Tente novamente em instantes.')
        task = asyncio.create_task(compute())
        _inflight[key] = task
        # Keep single-flight correct if the initiating HTTP request is cancelled.
        def finished(completed):
            _inflight.pop(key, None)
            if not completed.cancelled():
                completed.exception()  # retrieve any error even if all callers left
        task.add_done_callback(finished)
        return await asyncio.shield(task)
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning('Semantic retrieval unavailable (%s)', type(exc).__name__)
        raise HTTPException(503, 'A base de conhecimento está temporariamente indisponível.') from None


async def close_rag():
    global _encoder, _preparation
    tasks = list(_inflight.values())
    if _preparation is not None:
        tasks.append(_preparation[1])
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    _inflight.clear()
    _encoder = None
    _preparation = None
