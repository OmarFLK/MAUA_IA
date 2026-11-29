"""Exercise the production imports and real encoder with a bounded CPU footprint."""
import json
import resource
from pathlib import Path
from backend import main
from backend.config import settings
from semob_ai.rag.semantic import SemanticEncoder


def main_check():
    encoder = SemanticEncoder(Path(settings.embedding_model_path))
    encoder.prepare()
    for text in ['Quilometragem improdutiva corresponde ao deslocamento sem passageiros.', 'ônibus ' * 2000]:
        for _ in range(3):
            encoder.encode([text])
    main.AnalyticsExecutor(settings.semob_database_file).execute(main.QueryPlan(dataset='line_daily', metrics=['trips']))
    # ru_maxrss is KiB on the Linux production image. Docker also enforces 512 MiB.
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    print(json.dumps({'encoder_ready': encoder.ready, 'encoder': encoder.fingerprint, 'peak_mb': round(peak, 1)}))
    if peak >= 470:
        raise RuntimeError('Insufficient memory headroom for the Free service')


if __name__ == '__main__':
    main_check()
