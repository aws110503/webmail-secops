"""Webmail application factory."""
from __future__ import annotations

import logging

from flask import Flask, render_template
from flask_wtf.csrf import CSRFError, CSRFProtect

from .config import Config
from .db import Database
from .observability import init_observability, setup_logging, setup_tracing
from .security import add_security_headers

csrf = CSRFProtect()


def create_app(config_class: type[Config] = Config) -> Flask:
    app = Flask(__name__)
    app.config.from_object(config_class)

    if not app.config.get("SECRET_KEY"):
        raise RuntimeError("SECRET_KEY environment variable is required")

    if app.config.get("TRUST_PROXY"):
        # request.scheme / remote_addr come from Nginx's X-Forwarded-* headers
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=0)

    setup_logging(app.config["LOG_LEVEL"], app.config["APP_NAME"], app.config["APP_VERSION"])

    db = Database(app.config["DATABASE_URL"])
    db.create_all()
    app.extensions["db"] = db

    csrf.init_app(app)
    setup_tracing(app, db.engine)
    init_observability(app)
    app.after_request(add_security_headers)

    from .routes import auth_bp, contacts_bp, health_bp, mail_bp
    for bp in (auth_bp, mail_bp, contacts_bp, health_bp):
        app.register_blueprint(bp)
    csrf.exempt(health_bp)

    @app.errorhandler(CSRFError)
    def _csrf(e):
        logging.getLogger("webmail.audit").warning("csrf_rejected", extra={"reason": e.description})
        return render_template("error.html", code=400, message="Invalid or expired form."), 400

    @app.errorhandler(404)
    def _404(e):
        return render_template("error.html", code=404, message="Page not found."), 404

    @app.errorhandler(413)
    def _413(e):
        return render_template("error.html", code=413, message="Attachment too large."), 413

    @app.errorhandler(500)
    def _500(e):
        return render_template("error.html", code=500, message="Internal error."), 500

    logging.getLogger("webmail").info("app_started", extra={"version": app.config["APP_VERSION"]})
    return app
