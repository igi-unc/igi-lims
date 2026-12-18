import os
from flask import Flask, render_template, g

from . import db, auth


def create_app(test_config=None):
    app = Flask(__name__, instance_relative_config=False)
    app.config.from_object("config")
    if test_config:
        app.config.update(test_config)

    if app.config.get("ON_CLOUD_RUN") and app.config.get("SECRET_KEY") in (None, "", "change-me-before-deploying"):
        raise RuntimeError("LIMS_SECRET_KEY must be set on Cloud Run")

    if app.config.get("BEHIND_PROXY"):
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    db.init_app(app)
    app.register_blueprint(auth.bp)

    from .views import main, samples, participants, admin, api, qcimport, demo, collections, printing, seqqc, reagents, \
        automation, automation_api, analysis, queue, results, pvacview
    for m in (main, samples, participants, admin, api, qcimport, demo, collections, printing, seqqc, reagents, automation,
              automation_api, analysis, queue, results, pvacview):
        app.register_blueprint(m.bp)
    app.register_blueprint(queue.tasks_bp)

    @app.context_processor
    def queue_badge():
        """How many things wait on a person, for the Queue menu item."""
        from flask import g
        if not getattr(g, "user", None) or g.user["role"] == "printer":
            return {}
        try:
            from .dashboard import queue_count
            return {"queue_count": queue_count(db.get_db())}
        except Exception:                      # a database from before the automation tables
            return {}

    @app.template_filter("yymmmdd")
    def yymmmdd(value):
        """ISO date -> 26SEP29, as printed in sample IDs."""
        from .ids import format_yymmmdd
        try:
            return format_yymmmdd(value) if value else ""
        except (ValueError, TypeError):
            return value

    @app.template_filter("lims_number")
    def lims_number(n):
        """LIMS number as printed: zero-padded to LIMS_NUMBER_DIGITS."""
        from .db import format_serial
        return format_serial(n)

    @app.template_filter("short_id")
    def short_id(sample_id):
        """Fraction-material-aliquot part of a sample ID (what distinguishes tubes within a collection)."""
        from .ids import segment_names
        if not sample_id:
            return ""
        parts = dict(zip(segment_names(), sample_id.split(app.config["ID_SEPARATOR"])))
        return "-".join(parts.get(k, "") for k in ("fraction", "material", "aliquot"))

    @app.template_filter("kv")
    def kv(text):
        """Render a JSON object as 'key: value' lines for the audit views."""
        import json
        from markupsafe import Markup, escape
        if not text:
            return ""
        try:
            obj = json.loads(text)
        except (TypeError, ValueError):
            return text
        if not isinstance(obj, dict):
            return text
        rows = "".join(f"<div><span class='k'>{escape(k)}</span> {escape('' if v is None else v)}</div>"
                       for k, v in obj.items())
        return Markup(f"<div class='kv'>{rows}</div>")

    @app.errorhandler(403)
    def forbidden(e):
        return render_template("error.html", code=403, message="You do not have permission to do that."), 403

    @app.errorhandler(404)
    def not_found(e):
        return render_template("error.html", code=404, message="Not found."), 404

    return app
