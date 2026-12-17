"""Results (build spec, Results): the summaries the worker's per-workflow summarizers made of succeeded runs.

/results lists summarized runs, newest first, with their headline values; /results/<run> shows one run's summary.
Every workflow's summary is drawn the same way (lims/results.py); links to files open the Cloud Console, where a
person needs their own read access to the results bucket.
"""
import re

from flask import Blueprint, abort, render_template, request

from .. import automation as A, dashboard, results as R
from ..auth import login_required
from ..db import get_db

bp = Blueprint("results", __name__, url_prefix="/results")


def console_url(uri):
    """A gs:// object opens its details page in the Cloud Console; a prefix (ending in /) opens the folder."""
    m = re.fullmatch(r"gs://([a-z0-9][a-z0-9._-]*[a-z0-9])/(.*)", uri or "")
    if not m:
        return None
    bucket, path = m.groups()
    if not path or path.endswith("/"):
        return f"https://console.cloud.google.com/storage/browser/{bucket}/{path}"
    return f"https://console.cloud.google.com/storage/browser/_details/{bucket}/{path}"


@bp.app_template_filter("console_url")
def _console_url_filter(uri):
    return console_url(uri)


@bp.route("/")
@login_required
def index():
    conn = get_db()
    participant = (request.args.get("participant") or "").strip() or None
    workflow = (request.args.get("workflow") or "").strip() or None
    participants, workflows = R.filters(conn)
    return render_template("results/index.html", rows=R.listing(conn, participant, workflow),
                           participants=participants, workflows=workflows, participant=participant, workflow=workflow)


@bp.route("/<run_id>")
@login_required
def run(run_id):
    conn = get_db()
    try:
        rid = A.parse("r", run_id)
        view = dashboard.run_page(conn, rid)
    except (A.NotFound, A.Invalid):
        abort(404)
    return render_template("results/run.html", r=view, s=R.get(conn, rid))
