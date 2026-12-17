"""Analysis dashboard (WP3 LIMS pages): where libraries and workflow runs are, and what is waiting on a person."""
from flask import Blueprint, abort, jsonify, render_template

import json

from .. import automation as A, dashboard, storage
from ..auth import login_required
from ..db import get_db

bp = Blueprint("analysis", __name__, url_prefix="/analysis")


@bp.route("/")
@login_required
def overview():
    from .. import groups as G
    conn = get_db()
    ready = [p for p in G.plans(conn) if not set(p["waiting"]) & {"in_flight", "already_run"}]
    conn.commit()                                   # plans bring the default analysis groups up to date
    return render_template("analysis/dashboard.html", d=dashboard.build(conn), ready=ready)


@bp.route("/data.json")
@login_required
def data():
    return jsonify(dashboard.build(get_db()))


@bp.route("/runs/<run_id>")
@login_required
def run(run_id):
    """One run: its inputs, state, the manifest it gave the workflow engine, and where its logs are."""
    try:
        view = dashboard.run_page(get_db(), A.parse("r", run_id))
    except A.NotFound:
        abort(404)
    return render_template("analysis/run.html", r=view)


@bp.route("/runs/<run_id>/live.json")
@login_required
def run_live(run_id):
    """The run's live view: the tail of the engine's console and its tasks, as the runner last wrote them
    (<results_uri>_run/live.json, every 20 seconds or so while it runs)."""
    try:
        r = A._run_row(get_db(), A.parse("r", run_id))
    except A.NotFound:
        abort(404)
    out = {"run_id": A.fmt("r", r["id"]), "state": r["state"], "progress": A.run_progress(r), "live": None, "error": None}
    if r["state"] != "queued" and r["results_uri"]:
        try:
            data = storage.read_run_file(r["results_uri"].rstrip("/") + "/_run/live.json")
            out["live"] = json.loads(data) if data else None
        except (RuntimeError, OSError, ValueError) as e:
            out["error"] = str(e) or type(e).__name__
    return jsonify(out)
