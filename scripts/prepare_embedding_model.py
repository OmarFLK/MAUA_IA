"""Download a reviewed revision once, outside the chat request path."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
from huggingface_hub import hf_hub_download, snapshot_download
from semob_ai.rag.semantic import MODEL, DIMENSIONS, PIPELINE, REVISION, TOKENIZER_REPOSITORY, TOKENIZER_REVISION


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, default=Path('models/semob-multilingual'))
    parser.add_argument('--revision', default=REVISION, help='Reviewed HF commit SHA')
    args = parser.parse_args()
    repository = MODEL
    revision = args.revision
    if revision != REVISION:
        raise ValueError('Review the encoder pipeline before changing its revision')
    args.output.mkdir(parents=True, exist_ok=True)
    snapshot_download(repository, revision=revision, local_dir=str(args.output),
        allow_patterns=['*.json', 'onnx/model_int8.onnx', 'README.md', 'LICENSE*', 'NOTICE*'])
    hf_hub_download(TOKENIZER_REPOSITORY, 'sentencepiece.bpe.model', revision=TOKENIZER_REVISION, local_dir=str(args.output))
    files = {str(path.relative_to(args.output)).replace('\\', '/'): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in args.output.rglob('*') if path.is_file() and '.cache' not in path.parts and path.name != 'embedding-manifest.json'}
    manifest = {'model': MODEL, 'repository': repository, 'revision': revision,
        'tokenizer_repository': TOKENIZER_REPOSITORY, 'tokenizer_revision': TOKENIZER_REVISION,
        'dimensions': DIMENSIONS, 'pipeline': PIPELINE, 'files': files}
    (args.output / 'embedding-manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    print(f'Prepared {MODEL}; pinned revision {revision}; keep model files outside Git.')


if __name__ == '__main__':
    main()
