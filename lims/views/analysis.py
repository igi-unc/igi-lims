"""Analysis dashboard (WP3 LIMS pages): where libraries and workflow runs are, and what is waiting on a person."""
from flask import Blueprint, abort, jsonify, render_template

from .. import automation as A, dashboard
from ..auth import login_required
from ..db import get_db

bp = Blueprint("analysis", __name__, url_prefix="/analysis")


@bp.route("/")
@login_required
def overview():
    return render_template("analysis/dashboard.html", d=dashboard.build(get_db()))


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
