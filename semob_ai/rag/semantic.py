"""Offline, revision-pinned ONNX sentence encoder. No downloads in requests."""
from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path

import numpy as np

MODEL = 'Xenova/paraphrase-multilingual-MiniLM-L12-v2'
DIMENSIONS = 384
PIPELINE = 'ort-1.32.0:minilm-int8:sentencepiece-0.2.1:literal-specials:max128:mean-normalized:v2'
REVISION = '2c4055b12046f11709e9df2c122e59ffbdc2f900'
TOKENIZER_REPOSITORY = 'sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2'
TOKENIZER_REVISION = 'e8f8c211226b894fcb81acc59f3b34ba3efd5f42'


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
        self._tokenizer = None
        self._lock = threading.Lock()
        self._ready = False

    @property
    def ready(self) -> bool:
        return self._ready

    def prepare(self) -> None:
        """Verify weights, load the runtime and validate one actual embedding."""
        if not self._ready:
            self.encode(['Verificação de prontidão da base de conhecimento.'])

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
                import onnxruntime as ort
                import sentencepiece as spm
                # SentencePiece avoids retaining a second, large tokenizer vocabulary.
                self._tokenizer = spm.SentencePieceProcessor(model_file=str(self.directory / 'sentencepiece.bpe.model'))
                options = ort.SessionOptions()
                options.intra_op_num_threads = options.inter_op_num_threads = 1
                options.enable_cpu_mem_arena = False
                self._model = ort.InferenceSession(str(self.directory / 'onnx/model_int8.onnx'),
                    sess_options=options, providers=['CPUExecutionProvider'])
            rows = []
            # One sequence at a time bounds activations independently of caller batch size.
            for value in texts:
                pieces = self._tokenizer.encode(value, out_type=int)[:126]
                ids = np.asarray([[0] + [piece + 1 if piece else 3 for piece in pieces] + [2]], dtype=np.int64)
                inputs = {'input_ids': ids, 'attention_mask': np.ones_like(ids), 'token_type_ids': np.zeros_like(ids)}
                hidden = self._model.run(['last_hidden_state'], {item.name: inputs[item.name] for item in self._model.get_inputs()})[0]
                rows.append(hidden[0].mean(axis=0))
        result = []
        for row in rows:
            vector = np.asarray(row, dtype=np.float32)
            norm = float(np.linalg.norm(vector))
            if vector.shape != (DIMENSIONS,) or not np.isfinite(vector).all() or norm == 0:
                raise ValueError('Invalid semantic embedding')
            result.append((vector / norm).tolist())
        if result:
            self._ready = True
        return result

    def chunks(self, text: str, size: int = 120, overlap: int = 20) -> list[str]:
        import sentencepiece as spm
        if not 0 <= overlap < size <= 126:
            raise ValueError('Invalid chunk token limits')
        tokenizer = spm.SentencePieceProcessor(model_file=str(self.directory / 'sentencepiece.bpe.model'))
        offsets = [(piece.begin, piece.end) for piece in tokenizer.encode(text, out_type='immutable_proto').pieces]
        result = []
        for start in range(0, len(offsets), size - overlap):
            group = offsets[start:start + size]
            value = text[group[0][0]:group[-1][1]].strip()
            if value:
                result.append(value)
        return result
