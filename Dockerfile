FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN addgroup --system app && adduser --system --ingroup app app

COPY requirements-api.txt requirements-rag.txt ./
RUN python -m pip install --upgrade pip && python -m pip install -r requirements-rag.txt

COPY alembic.ini ./
COPY alembic ./alembic
COPY backend ./backend
COPY semob_ai ./semob_ai
COPY prompts ./prompts
COPY knowledge ./knowledge
COPY scripts/__init__.py scripts/index_documents.py scripts/build_cmob_data.py scripts/prepare_embedding_model.py scripts/index_semantic_documents.py ./scripts/
COPY migrations ./migrations
COPY data/public ./data/public

RUN mkdir -p /app/data/database \
    && python -m scripts.build_cmob_data \
    && python -m scripts.index_documents \
    && python -m scripts.prepare_embedding_model --revision faf4aa4225822f3bc6376869cb1164e8e3feedd0 \
    && chown -R app:app /app
USER app

EXPOSE 8000

CMD ["sh", "-c", "alembic upgrade head && uvicorn backend.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
