"""Metrics (Prometheus), structured logs (JSON → Loki) and traces (OTLP → Tempo).

Metrics follow the RED method (Rate, Errors, Duration) per route, plus
business/security metrics (logins, mails sent) used by dashboards and alerts.
"""
from __future__ import annotations

import logging
import os
import sys
import time

from flask import Flask, Response, g, request
from opentelemetry import trace
from prometheus_client import (CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge,
                               Histogram, generate_latest, multiprocess)
from pythonjsonlogger.json import JsonFormatter

# --------------------------------------------------------------------------- metrics
# Buckets tuned for a web UI: most requests should be < 300 ms
_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1, 1.5, 2.5, 5, 10)

HTTP_REQUESTS = Counter("webmail_http_requests_total", "HTTP requests",
                        ["method", "endpoint", "status"])
HTTP_LATENCY = Histogram("webmail_http_request_duration_seconds", "HTTP request latency",
                         ["method", "endpoint"], buckets=_BUCKETS)
HTTP_IN_PROGRESS = Gauge("webmail_http_requests_in_progress", "In-flight requests",
                         multiprocess_mode="livesum")
LOGINS = Counter("webmail_logins_total", "Login attempts", ["result"])  # success|failure|error
MAILS_SENT = Counter("webmail_mails_sent_total", "Mails sent", ["result"])
MAIL_BACKEND_LATENCY = Histogram("webmail_mail_backend_duration_seconds",
                                 "IMAP/SMTP operation latency", ["operation"], buckets=_BUCKETS)
MAIL_BACKEND_ERRORS = Counter("webmail_mail_backend_errors_total",
                              "IMAP/SMTP operation errors", ["operation"])
APP_INFO = Gauge("webmail_app_info", "Build info", ["version"], multiprocess_mode="max")

_SKIP = {"metrics", "health.live", "health.ready", "static"}


def metrics_response() -> Response:
    if "PROMETHEUS_MULTIPROC_DIR" in os.environ:  # Gunicorn with several workers
        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)
    else:
        from prometheus_client import REGISTRY as registry
    return Response(generate_latest(registry), mimetype=CONTENT_TYPE_LATEST)


# --------------------------------------------------------------------------- logging
class _TraceContextFilter(logging.Filter):
    """Adds trace_id/span_id to every log line → click from Loki to Tempo in Grafana."""

    def filter(self, record: logging.LogRecord) -> bool:
        ctx = trace.get_current_span().get_span_context()
        record.trace_id = format(ctx.trace_id, "032x") if ctx.is_valid else ""
        record.span_id = format(ctx.span_id, "016x") if ctx.is_valid else ""
        return True


def setup_logging(level: str, service: str, version: str) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter(
        "%(asctime)s %(levelname)s %(name)s %(message)s",
        rename_fields={"asctime": "ts", "levelname": "level", "name": "logger"},
        static_fields={"service": service, "version": version}))
    handler.addFilter(_TraceContextFilter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    logging.getLogger("werkzeug").setLevel(logging.WARNING)  # access logs come from Nginx


# --------------------------------------------------------------------------- tracing
def setup_tracing(app: Flask, db_engine) -> None:
    endpoint = app.config.get("OTEL_ENDPOINT")
    if not endpoint:
        return
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.flask import FlaskInstrumentor
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider(resource=Resource.create({
        "service.name": app.config["APP_NAME"],
        "service.version": app.config["APP_VERSION"],
        "deployment.environment": os.getenv("DEPLOY_ENV", "test"),
    }))
    provider.add_span_processor(BatchSpanProcessor(
        OTLPSpanExporter(endpoint=endpoint.rstrip("/") + "/v1/traces")))
    trace.set_tracer_provider(provider)
    FlaskInstrumentor().instrument_app(app, excluded_urls="metrics,healthz,readyz,static")
    SQLAlchemyInstrumentor().instrument(engine=db_engine)


# --------------------------------------------------------------------------- wiring
def init_observability(app: Flask) -> None:
    log = logging.getLogger("webmail.http")
    APP_INFO.labels(app.config["APP_VERSION"]).set(1)

    @app.before_request
    def _start():
        g._t0 = time.perf_counter()
        HTTP_IN_PROGRESS.inc()

    @app.after_request
    def _record(response):
        endpoint = request.endpoint or "unknown"  # route name, never raw path (cardinality)
        if hasattr(g, "_t0"):
            HTTP_IN_PROGRESS.dec()
            elapsed = time.perf_counter() - g._t0
            if endpoint not in _SKIP:
                HTTP_REQUESTS.labels(request.method, endpoint, response.status_code).inc()
                HTTP_LATENCY.labels(request.method, endpoint).observe(elapsed)
                log.info("request", extra={
                    "method": request.method, "endpoint": endpoint, "path": request.path,
                    "status": response.status_code, "duration_ms": round(elapsed * 1000, 1),
                    "client_ip": request.headers.get("X-Real-IP", request.remote_addr),
                    "user": g.get("username", "-")})
            del g._t0
        return response

    @app.teardown_request
    def _teardown(exc):
        if exc is not None and hasattr(g, "_t0"):  # unhandled exception path
            HTTP_IN_PROGRESS.dec()

    app.add_url_rule("/metrics", "metrics", metrics_response)
