# syntax=docker/dockerfile:1
# ---------------------------------------------------------------------------
# Webmail image: multi-stage, non-root, no build tools in the final image.
# Scanned by Trivy in CI (Step 5).
# ---------------------------------------------------------------------------

# ---- Stage 1: install Python dependencies into an isolated prefix ----------
FROM python:3.12-slim AS builder
WORKDIR /build
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

# ---- Stage 2: runtime ------------------------------------------------------
FROM python:3.12-slim

ARG APP_VERSION=dev
LABEL org.opencontainers.image.title="webmail" \
      org.opencontainers.image.description="Simplified webmail for the DevSecOps platform" \
      org.opencontainers.image.version="${APP_VERSION}"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    APP_VERSION=${APP_VERSION} \
    PROMETHEUS_MULTIPROC_DIR=/tmp/prom

# Unprivileged user; source files stay owned by root (read-only for the app)
RUN groupadd --system app && \
    useradd --system --gid app --home-dir /app --shell /usr/sbin/nologin app

COPY --from=builder /install /usr/local
WORKDIR /app
COPY app/ app/
COPY wsgi.py gunicorn.conf.py ./

USER app
EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=3s --start-period=15s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"]

CMD ["gunicorn", "-c", "gunicorn.conf.py", "wsgi:app"]
