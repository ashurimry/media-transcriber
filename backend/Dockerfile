# syntax=docker/dockerfile:1
#
# One Dockerfile, two runtime targets:
#   api    - FastAPI server (no ffmpeg, no inference stack: small image)
#   worker - RQ worker + ffmpeg + faster-whisper, with the model baked into the image

FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /srv
RUN useradd --system --uid 10001 --create-home appuser \
    && mkdir /data && chown appuser /data


# ---------------------------------------------------------------- api
FROM base AS api
COPY pyproject.toml ./
COPY app ./app
RUN pip install .
USER appuser
ENV DATA_DIR=/data
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/api/health', timeout=2)"
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]


# ------------------------------------------------------------- worker
FROM base AS worker
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml ./
COPY app ./app
RUN pip install ".[worker]"

# Bake the model into the image so the first job does not wait on a download and the worker
# runs offline. Changing the model means rebuilding with a different WHISPER_MODEL build arg.
ARG WHISPER_MODEL=small
ENV WHISPER_MODEL=${WHISPER_MODEL} \
    WHISPER_MODEL_DIR=/models \
    DATA_DIR=/data
RUN mkdir /models \
    && python -c "from faster_whisper.utils import download_model; download_model('${WHISPER_MODEL}', cache_dir='/models')" \
    && chown -R appuser /models
# The model is baked in, so never go to the network at runtime (faster start, works offline).
ENV HF_HUB_OFFLINE=1

USER appuser
CMD ["python", "-m", "app.worker.main"]
