"""Configuration, read from environment variables (12-factor)."""
import os


def _bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).lower() in ("1", "true", "yes", "on")


class Config:
    # Flask
    SECRET_KEY = os.getenv("SECRET_KEY")  # mandatory outside tests, checked in create_app()
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = _bool("SESSION_COOKIE_SECURE", True)
    PERMANENT_SESSION_LIFETIME = int(os.getenv("SESSION_LIFETIME_SECONDS", "3600"))
    MAX_CONTENT_LENGTH = int(os.getenv("MAX_UPLOAD_MB", "10")) * 1024 * 1024
    WTF_CSRF_ENABLED = True

    # Behind a reverse proxy (Nginx): trust ONE hop of X-Forwarded-For/-Proto
    TRUST_PROXY = _bool("TRUST_PROXY", False)

    # Mail server (GreenMail in test, any IMAP/SMTP server otherwise)
    IMAP_HOST = os.getenv("IMAP_HOST", "localhost")
    IMAP_PORT = int(os.getenv("IMAP_PORT", "3143"))
    SMTP_HOST = os.getenv("SMTP_HOST", "localhost")
    SMTP_PORT = int(os.getenv("SMTP_PORT", "3025"))
    MAIL_DOMAIN = os.getenv("MAIL_DOMAIN", "webmail.local")
    MAIL_TIMEOUT = float(os.getenv("MAIL_TIMEOUT_SECONDS", "10"))

    # Database (contacts + audit log)
    DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///webmail.db")

    # Observability
    APP_NAME = os.getenv("OTEL_SERVICE_NAME", "webmail")
    APP_VERSION = os.getenv("APP_VERSION", "dev")
    LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
    OTEL_ENDPOINT = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")  # tracing disabled if unset


class TestConfig(Config):
    TESTING = True
    SECRET_KEY = "test-only-not-a-secret"
    SESSION_COOKIE_SECURE = False
    WTF_CSRF_ENABLED = False
    DATABASE_URL = "sqlite:///:memory:"
    OTEL_ENDPOINT = None
