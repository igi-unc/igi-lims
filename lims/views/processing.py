"""Processing dashboard (WP3 LIMS pages): where libraries and workflow runs are, and what is waiting on a person."""
from flask import Blueprint, jsonify, render_template

from .. import dashboard
from ..auth import login_required
from ..db import get_db

bp = Blueprint("processing", __name__, url_prefix="/processing")


@bp.route("/")
@login_required
def overview():
    return render_template("processing/dashboard.html", d=dashboard.build(get_db()))


@bp.route("/data.json")
@login_required
def data():
    return jsonify(dashboard.build(get_db()))
