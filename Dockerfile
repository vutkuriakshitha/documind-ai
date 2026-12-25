FROM python:3.12-slim-bookworm

RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
# One thread each and fewer memory pools: this keeps DocuMind well inside 512 MB.
ENV PYTHONUNBUFFERED=1 OMP_NUM_THREADS=1 OMP_THREAD_LIMIT=1 MALLOC_ARENA_MAX=2 DOCUMIND_THREADS=1

COPY requirements-core.txt .
RUN pip install --no-cache-dir -r requirements-core.txt

COPY documind ./documind
COPY samples ./samples
COPY frontend ./frontend

# Index the sample library now, so that a new container answers from its first second.
RUN DOCUMIND_DATA_DIR=/app/seed python -m documind.cli prepare \
 && python -m compileall -q documind \
 && useradd --create-home documind \
 && mkdir /data && chown -R documind /data

USER documind
ENV DOCUMIND_DATA_DIR=/data DOCUMIND_SEED_DIR=/app/seed/samples HOST=0.0.0.0 PORT=8000
EXPOSE 8000
CMD ["python", "-m", "documind"]
