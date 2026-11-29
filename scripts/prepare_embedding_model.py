"""Download a reviewed revision once, outside the chat request path."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
from huggingface_hub import HfApi, snapshot_download
from semob_ai.rag.semantic import MODEL, DIMENSIONS, PIPELINE


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, default=Path('models/semob-multilingual'))
    parser.add_argument('--revision', help='HF commit SHA; omitted only for first-time resolution')
    args = parser.parse_args()
    repository = 'qdrant/paraphrase-multilingual-MiniLM-L12-v2-onnx-Q'
    revision = args.revision or HfApi().model_info(repository).sha
    args.output.mkdir(parents=True, exist_ok=True)
    snapshot_download(repository, revision=revision, local_dir=str(args.output),
        allow_patterns=['*.json', '*.onnx', 'onnx/*.onnx', '*.txt', 'README.md', 'LICENSE*', 'NOTICE*'])
    files = {str(path.relative_to(args.output)).replace('\\', '/'): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in args.output.rglob('*') if path.is_file() and '.cache' not in path.parts and path.name != 'embedding-manifest.json'}
    manifest = {'model': MODEL, 'repository': repository, 'revision': revision,
        'dimensions': DIMENSIONS, 'pipeline': PIPELINE, 'files': files}
    (args.output / 'embedding-manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    print(f'Prepared {MODEL}; pinned revision {revision}; keep model files outside Git.')


if __name__ == '__main__':
    main()
