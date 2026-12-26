# MaintiDoc — image unique pour l'API, le serveur MCP, l'interface Streamlit et les bots (Étape 7).
# La commande change selon le service (docker-compose.yml). Utilisateur non-root, dépendances figées.
#   docker build -t maintidoc:${MAINTIDOC_VERSION:-1.0.0} .
FROM python:3.13-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    HF_HOME=/app/models/hf PYTHONPATH=/app

# OCR local (Tesseract + français) et bibliothèques de rendu PDF
RUN apt-get update && apt-get install -y --no-install-recommends \
        tesseract-ocr tesseract-ocr-fra tesseract-ocr-eng poppler-utils curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt requirements-bots.txt constraints.txt ./
RUN pip install -r requirements.txt -c constraints.txt && pip install -r requirements-bots.txt -c constraints.txt

COPY maintidoc ./maintidoc
COPY app ./app
COPY frontends ./frontends
COPY scripts ./scripts
COPY prompts ./prompts
COPY config ./config
COPY docs ./docs
COPY .streamlit ./.streamlit
COPY data/eval/photos ./demo_photos

RUN useradd --create-home --uid 10001 maintidoc && mkdir -p /app/data /app/models && chown -R maintidoc /app
USER maintidoc

ARG MAINTIDOC_VERSION=1.0.0
ENV MAINTIDOC_VERSION=${MAINTIDOC_VERSION}
LABEL org.opencontainers.image.title="MaintiDoc" org.opencontainers.image.version="${MAINTIDOC_VERSION}"

EXPOSE 8000 8501 8765
HEALTHCHECK --interval=30s --timeout=5s --retries=5 CMD curl -fs http://localhost:8000/health || exit 1
CMD ["uvicorn", "maintidoc.api.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
