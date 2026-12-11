"""Queue (WP3 LIMS pages): everything waiting on a person, with the actions to clear it. The actions post to the
session-only routes in views/automation.py; viewers see the lists without them."""
from flask import Blueprint, jsonify, render_template

from .. import dashboard
from ..auth import login_required
from ..db import get_db

bp = Blueprint("queue", __name__, url_prefix="/queue")


@bp.route("/")
@login_required
def index():
    return render_template("queue/index.html", q=dashboard.queue(get_db()))


@bp.route("/data.json")
@login_required
def data():
    return jsonify(dashboard.queue(get_db()))
