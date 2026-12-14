"""Queue (WP3 LIMS pages): everything waiting on a person, with the actions to clear it. The actions post to the
session-only routes in views/automation.py; viewers see the lists without them."""
from flask import Blueprint, abort, jsonify, redirect, render_template, url_for

from .. import automation as A, dashboard
from ..auth import login_required
from ..db import get_db

bp = Blueprint("queue", __name__, url_prefix="/queue")
# Pages Slack notices link to (build spec: /deliveries/<id>, /tasks/<id>, opaque ids only).
tasks_bp = Blueprint("tasks", __name__)


@bp.route("/")
@login_required
def index():
    return render_template("queue/index.html", q=dashboard.queue(get_db()))


@bp.route("/data.json")
@login_required
def data():
    return jsonify(dashboard.queue(get_db()))


@tasks_bp.route("/tasks/<tid>")
@login_required
def detail(tid):
    try:
        view = dashboard.task_page(get_db(), A.parse("t", tid))
    except A.NotFound:
        abort(404)
    return render_template("queue/task.html", v=view)


@tasks_bp.route("/deliveries/<did>")
@login_required
def delivery(did):
    """A delivery is worked on in the Queue: go to its card there."""
    try:
        A.parse("d", did)
    except A.NotFound:
        abort(404)
    return redirect(url_for("queue.index") + f"#delivery-{did}")
