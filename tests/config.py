"""Test configuration. Lives in tests/ so production code never ships test settings
(fixed secret key, CSRF disabled), and SAST tools scanning app/ never see them."""
from app.config import Config


class TestConfig(Config):
    __test__ = False  # not a pytest test class, despite the name
    TESTING = True
    SECRET_KEY = "test-only-not-a-secret"
    SESSION_COOKIE_SECURE = False
    WTF_CSRF_ENABLED = False
    DATABASE_URL = "sqlite:///:memory:"
    OTEL_ENDPOINT = None
