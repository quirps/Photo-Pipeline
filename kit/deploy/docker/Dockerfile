# Photo Pipeline staging service (CPU)
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    REMBG_HOME=/models \
    U2NET_HOME=/models/models \
    PIPELINE_STAGE_AI=0 \
    PYTHONPATH=/app/kit/server

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates curl libglib2.0-0 libgomp1 libgl1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY deploy/requirements-cpu.txt /tmp/requirements.txt
RUN python -m pip install --no-cache-dir --upgrade pip \
    && python -m pip install --no-cache-dir -r /tmp/requirements.txt

COPY kit/server /app/kit/server
COPY kit/tools /app/kit/tools
COPY models /models
COPY deploy/entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chmod +x /usr/local/bin/entrypoint.sh \
    && useradd --create-home --uid 10001 pipeline \
    && mkdir -p /data \
    && chown -R pipeline:pipeline /data /app \
    && chmod -R a+rX /models

ENV PORT=8789
EXPOSE 8789
VOLUME ["/data"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=45s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${PORT}/health" || exit 1

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
