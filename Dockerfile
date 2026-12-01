# syntax=docker/dockerfile:1
# ---------------------------------------------------------------------------
# Webmail image, hardened ("distroless"):
#   * runtime = gcr.io/distroless/python3-debian13: the Python 3.13 interpreter and
#     the few libraries it needs. NO shell, NO package manager, NO pip, NO
#     util-linux/ncurses/perl, so most base-image CVEs disappear and an attacker
#     who gets code execution finds no tools to work with.
#   * runs as the built-in unprivileged user "nonroot" (uid 65532)
#   * dependencies are installed in a separate builder stage (same Python minor
#     version, 3.13) and only the installed packages are copied over
# Scanned by Trivy in CI; the exact image that was scanned is the one published.
# ---------------------------------------------------------------------------

# ---- Stage 1: install Python dependencies --------------------------------
FROM python:3.13-slim AS builder
WORKDIR /build
COPY requirements.txt .
RUN pip install --no-cache-dir --target=/deps -r requirements.txt

# ---- Stage 2: distroless runtime ------------------------------------------
FROM gcr.io/distroless/python3-debian13:nonroot

ARG APP_VERSION=dev
LABEL org.opencontainers.image.title="webmail" \
      org.opencontainers.image.description="Simplified webmail for the DevSecOps platform" \
      org.opencontainers.image.version="${APP_VERSION}" \
      org.opencontainers.image.base.name="gcr.io/distroless/python3-debian13:nonroot"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/deps \
    APP_VERSION=${APP_VERSION} \
    PROMETHEUS_MULTIPROC_DIR=/tmp/prom

COPY --from=builder /deps /deps
WORKDIR /app
COPY app/ app/
COPY wsgi.py gunicorn.conf.py ./

USER nonroot
EXPOSE 8000

# No shell and no curl in the image: the healthcheck is a Python one-liner
HEALTHCHECK --interval=15s --timeout=3s --start-period=15s --retries=3 \
  CMD ["/usr/bin/python3", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"]

ENTRYPOINT ["/usr/bin/python3"]
CMD ["-m", "gunicorn", "-c", "gunicorn.conf.py", "wsgi:app"]
