import asyncio
import hashlib
import json
import os
import uuid
from pathlib import Path

import pytest


def test_semantic_encoder_rejects_modified_model_before_loading(tmp_path):
    from semob_ai.rag.semantic import SemanticEncoder, MODEL, DIMENSIONS, PIPELINE
    (tmp_path / 'tokenizer.json').write_text('{}')
    (tmp_path / 'weights.onnx').write_bytes(b'modified weights')
    manifest = {'model': MODEL, 'dimensions': DIMENSIONS, 'pipeline': PIPELINE,
        'revision': '0' * 40, 'files': {
            'tokenizer.json': hashlib.sha256(b'{}').hexdigest(),
            'weights.onnx': hashlib.sha256(b'original weights').hexdigest(),
        }}
    (tmp_path / 'embedding-manifest.json').write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match='checksum'):
        SemanticEncoder(tmp_path).encode(['test'])


def test_rrf_is_deterministic_and_limits_document_duplicates():
    from backend.semantic_rag import fuse, vector_sql
    rows = [{'source': 'a', 'chunk_index': i, 'content': str(i)} for i in range(4)]
    result = fuse(rows, [rows[1], rows[0]], 4)
    assert len(result) == 2
    assert {item.chunk_index for item in result} == {0, 1}
    tied = fuse([rows[1], rows[0]], [rows[0], rows[1]], 2)
    assert tied[0].chunk_index == 1
    for invalid in [None, [0] * 10, [float('nan')] * 384, ['bad'] * 384]:
        with pytest.raises((ValueError, TypeError)):
            vector_sql(invalid)


def test_concurrent_readiness_prepares_runtime_once_off_event_loop(monkeypatch):
    import threading
    import time
    from backend import semantic_rag
    from backend.config import settings
    monkeypatch.setattr(settings, 'rag_backend', 'pgvector')
    monkeypatch.setattr(semantic_rag, '_preparation', None)
    owner_thread = threading.get_ident()
    class Encoder:
        fingerprint = 'synthetic-encoder'
        ready = False
        calls = 0
        def prepare(self):
            assert threading.get_ident() != owner_thread
            self.calls += 1
            time.sleep(.03)
            self.ready = True
    current = Encoder()
    monkeypatch.setattr(semantic_rag, 'encoder', lambda: current)
    async def active(): return {'id': 'synthetic', 'encoder': current.fingerprint}
    monkeypatch.setattr(semantic_rag, 'active_corpus', active)
    async def run():
        assert all(await asyncio.gather(*(semantic_rag.rag_available() for _ in range(12))))
        assert await semantic_rag.rag_available()
        assert current.calls == 1
    asyncio.run(run())


@pytest.mark.skipif(not os.environ.get('SEMOB_TEST_MODEL_PATH'), reason='Prepared encoder required')
def test_real_encoder_handles_portuguese_unicode_and_bounded_sequences():
    import numpy as np
    from semob_ai.rag.semantic import SemanticEncoder
    encoder = SemanticEncoder(Path(os.environ['SEMOB_TEST_MODEL_PATH']))
    text = 'Quilometragem improdutiva é o deslocamento de ônibus sem passageiros. 🚍 '
    chunks = encoder.chunks(text * 30)
    assert len(chunks) > 1
    assert all(value in text * 30 for value in chunks)
    vectors = encoder.encode([text, 'ônibus ' * 2000, '', '<mask>'])
    assert len(vectors) == 4
    assert all(len(v) == 384 and np.isfinite(v).all() and abs(np.linalg.norm(v)-1) < 1e-5 for v in vectors)
    assert encoder.ready


def test_cache_failures_and_invalid_payloads_are_misses(monkeypatch):
    from backend.cache import JsonCache
    from backend.config import settings
    monkeypatch.setattr(settings, 'cache_max_bytes', 1024)
    class Fake:
        async def get(self, key): return b'invalid json'
        async def set(self, *a, **kw): raise ConnectionError('offline')
        async def aclose(self): pass
    async def run():
        cache = JsonCache(Fake())
        assert await cache.get('broken') is None
        await cache.set('test', {'value': 1})
        assert cache.metrics['invalid'] == 1
        assert cache.metrics['error'] == 1
        assert await cache.get('test') is None
        await cache.close()
    asyncio.run(asyncio.wait_for(run(), timeout=30))


@pytest.mark.skipif(not os.environ.get('SEMOB_TEST_REDIS_URL'), reason='Dedicated test Redis required')
def test_real_redis_cache_roundtrip_and_prefix(monkeypatch):
    from redis.asyncio import Redis
    from backend.cache import JsonCache
    from backend.config import settings
    monkeypatch.setattr(settings, 'cache_timeout_ms', 1500)
    async def run():
        cache = JsonCache(Redis.from_url(os.environ['SEMOB_TEST_REDIS_URL'], protocol=2))
        key = cache.key('test', ['semantic-roundtrip', os.urandom(8).hex()])
        try:
            await cache.set(key, {'value': 'Ônibus'}, ttl=1)
            assert await cache.get(key) == {'value': 'Ônibus'}
            await asyncio.sleep(2)
            assert await cache.get(key) is None
        finally:
            await cache.close()
    asyncio.run(run())


@pytest.mark.skipif(not os.environ.get('SEMOB_TEST_RAG_DATABASE_URL') or not os.environ.get('SEMOB_TEST_MODEL_PATH'), reason='Dedicated pgvector and prepared model required')
def test_live_semantic_ingest_retrieval_versions_and_cache(tmp_path, monkeypatch):
    from sqlalchemy.ext.asyncio import create_async_engine
    from backend import database, semantic_rag, cache
    from backend.config import settings
    from scripts.index_semantic_documents import migrate, ingest
    from semob_ai.rag.semantic import SemanticEncoder
    from urllib.parse import urlsplit
    url = os.environ['SEMOB_TEST_RAG_DATABASE_URL']
    assert urlsplit(url).hostname in {'localhost', '127.0.0.1'}, 'Live tests require loopback, never a production database'
    monkeypatch.setattr(settings, 'rag_backend', 'pgvector')
    monkeypatch.setattr(settings, 'cache_enabled', bool(os.environ.get('SEMOB_TEST_REDIS_URL')))
    monkeypatch.setattr(settings, 'redis_url', os.environ.get('SEMOB_TEST_REDIS_URL', ''))
    monkeypatch.setattr(settings, 'cache_prefix', 'maua:semantic:test')
    monkeypatch.setattr(settings, 'cache_timeout_ms', 1500)
    monkeypatch.setattr(settings, 'embedding_model_path', os.environ['SEMOB_TEST_MODEL_PATH'])
    monkeypatch.setattr(cache, '_cache', None)
    monkeypatch.setattr(semantic_rag, '_encoder', None)
    root = tmp_path / 'authorized'
    root.mkdir()
    nonce = uuid.uuid4().hex
    (root / 'transport.md').write_text('O transporte público movimenta passageiros nos ônibus. A frota realiza viagens diárias.', encoding='utf-8')
    (root / 'kilometers.md').write_text('Quilometragem improdutiva corresponde ao deslocamento operacional sem atendimento de passageiros.', encoding='utf-8')
    async def run():
        engine = create_async_engine(url, pool_size=1, max_overflow=0,
            connect_args={'prepared_statement_name_func': lambda: '__test_' + uuid.uuid4().hex, 'statement_cache_size': 0, 'command_timeout': 15})
        monkeypatch.setattr(database, 'engine', engine)
        try:
            await migrate()
            encoder = SemanticEncoder(Path(settings.embedding_model_path))
            first = await ingest(root, encoder, nonce)
            assert first['status'] == 'published'
            assert first['chunks'] == 2
            assert 0 <= first['embedded'] <= 2  # a prior run may reuse either authorized chunk
            assert (await ingest(root, encoder, nonce))['status'] == 'unchanged'
            assert await semantic_rag.rag_available()
            rows = await semantic_rag.retrieve_chunks('deslocamentos sem transportar pessoas', limit=2)
            assert rows[0].source == 'kilometers.md'
            prior_hits = cache.get_cache().metrics['hit']
            cached = await semantic_rag.retrieve_chunks('deslocamentos sem transportar pessoas', limit=2)
            assert cached == rows
            if settings.cache_enabled:
                assert cache.get_cache().metrics['hit'] > prior_hits
            (root / 'kilometers.md').unlink()
            second = await ingest(root, encoder, nonce)
            assert second['corpus_id'] != first['corpus_id']
            assert second['embedded'] == 0  # unchanged chunk reused from prior version
            new = await semantic_rag.retrieve_chunks('deslocamentos sem transportar pessoas', limit=2)
            assert all(row.source != 'kilometers.md' for row in new)
        finally:
            await semantic_rag.close_rag()
            await cache.close_cache()
            await engine.dispose()
    asyncio.run(run())
