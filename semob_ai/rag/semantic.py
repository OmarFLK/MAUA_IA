"""Offline, revision-pinned ONNX sentence encoder. No downloads in requests."""
from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path

import numpy as np

MODEL = 'sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2'
DIMENSIONS = 384
PIPELINE = 'fastembed-0.7.4:minilm-multilingual:mean-normalized:v1'


class SemanticEncoder:
    def __init__(self, directory: Path):
        self.directory = directory.resolve()
        self.manifest = json.loads((self.directory / 'embedding-manifest.json').read_text())
        if self.manifest.get('model') != MODEL or self.manifest.get('pipeline') != PIPELINE or self.manifest.get('dimensions') != DIMENSIONS:
            raise ValueError('Unsupported embedding manifest')
        if len(self.manifest.get('revision', '')) != 40:
            raise ValueError('A pinned model revision is required')
        files = self.manifest.get('files', {})
        if 'tokenizer.json' not in files or not any(name.endswith('.onnx') for name in files):
            raise ValueError('Model artifacts are missing from the manifest')
        for name in files:
            path = (self.directory / name).resolve()
            if not path.is_relative_to(self.directory) or not path.is_file():
                raise ValueError('Missing or unsafe model artifact')
        self.fingerprint = hashlib.sha256(json.dumps(self.manifest, sort_keys=True).encode()).hexdigest()
        self._model = None
        self._lock = threading.Lock()

    def encode(self, texts: list[str]) -> list[list[float]]:
        with self._lock:
            if self._model is None:
                # Verify once on the encoder thread, never on the async loop.
                for name, expected in self.manifest['files'].items():
                    digest = hashlib.sha256()
                    with (self.directory / name).open('rb') as stream:
                        for block in iter(lambda: stream.read(4 * 1024 * 1024), b''):
                            digest.update(block)
                    if digest.hexdigest() != expected:
                        raise ValueError('Model artifact checksum mismatch')
                from fastembed import TextEmbedding
                self._model = TextEmbedding(MODEL, specific_model_path=str(self.directory),
                    local_files_only=True, threads=1, providers=['CPUExecutionProvider'])
            rows = list(self._model.embed(texts, batch_size=16))
        result = []
        for row in rows:
            vector = np.asarray(row, dtype=np.float32)
            norm = float(np.linalg.norm(vector))
            if vector.shape != (DIMENSIONS,) or not np.isfinite(vector).all() or norm == 0:
                raise ValueError('Invalid semantic embedding')
            result.append((vector / norm).tolist())
        return result

    def chunks(self, text: str, size: int = 120, overlap: int = 20) -> list[str]:
        from tokenizers import Tokenizer
        tokenizer = Tokenizer.from_file(str(self.directory / 'tokenizer.json'))
        tokenizer.no_truncation()
        tokenizer.no_padding()
        offsets = tokenizer.encode(text, add_special_tokens=False).offsets
        result = []
        for start in range(0, len(offsets), size - overlap):
            group = offsets[start:start + size]
            value = text[group[0][0]:group[-1][1]].strip()
            if value:
                result.append(value)
        return result
