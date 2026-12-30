FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    PORT=8080

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

COPY src ./src
COPY data ./data
COPY eval/eval_cases.csv ./eval/eval_cases.csv

# Pre-ingest Sprint 3 supplier docs into ChromaDB using local ONNX embeddings (no API keys needed).
RUN python -m p2p.research --ingest

EXPOSE 8080

CMD ["sh", "-c", "uvicorn p2p.api:app --host 0.0.0.0 --port ${PORT:-8080}"]
