"""People's automation actions: browser session only, never a token (build spec, Contracts > LIMS API additions).

Recording a sequencing submission, confirming a delivery, closing one unverified, withdrawing a library, bypassing a gate, pausing or resuming
automation, and launching, retrying or cancelling a run. Each needs the user or admin role (pausing: admin) and
is recorded in the audit log, a bypass also as a bypass row. The forms that call these arrive with the LIMS pages
(WP3); until then they take a JSON body or form fields and answer in JSON.
"""
import functools
import json

from flask import Blueprint, g, jsonify, request

from .. import automation as A
from ..auth import admin_required, writer_required
from ..db import get_db

bp = Blueprint("automation", __name__)


def _input():
    if request.is_json:
        d = request.get_json(silent=True)
        if not isinstance(d, dict):
            raise A.Invalid("the body must be a JSON object")
        return d
    d = request.form.to_dict()
    if "payload" in d:                        # a page may post a structured confirmation as one JSON field
        try:
            d.update(json.loads(d.pop("payload")))
        except ValueError:
            raise A.Invalid("payload is not JSON")
    return d


def action(view):
    @functools.wraps(view)
    def wrapped(**kw):
        conn = get_db()
        try:
            out = view(conn, g.user["username"], _input(), **kw)
            conn.commit()
            return jsonify(out)
        except A.Invalid as e:
            conn.rollback()
            return jsonify({"error": "invalid request", "problems": e.problems}), 400
        except A.Conflict as e:
            conn.rollback()
            return jsonify({"error": str(e), **e.extra}), 409
        except A.NotFound as e:
            conn.rollback()
            return jsonify({"error": str(e)}), 404
        except Exception:
            conn.rollback()
            raise
    return wrapped


@bp.route("/submissions", methods=("POST",))
@writer_required
@action
def submit(conn, user, d):
    """Record tubes sent for sequencing: {facility, submission?, libraries: [{lims_number, library_type, reason?,
    facility_library_name?}]}. Returns the libraries with their output IDs for the facility's sample sheet."""
    return {"libraries": A.submit_libraries(conn, user, d.get("facility"), d.get("libraries"), d.get("submission"))}


@bp.route("/deliveries/<did>/confirm", methods=("POST",))
@writer_required
@action
def confirm_delivery(conn, user, d, did):
    return A.confirm_delivery(conn, A.parse("d", did), user, d.get("libraries"), d.get("ignored") or [],
                              proposals=d.get("proposals"))


@bp.route("/deliveries/<did>/close", methods=("POST",))
@writer_required
@action
def close_delivery(conn, user, d, did):
    return A.close_unverified(conn, A.parse("d", did), user, d.get("reason"))


@bp.route("/libraries/<int:library_id>/withdraw", methods=("POST",))
@writer_required
@action
def withdraw_library(conn, user, d, library_id):
    return A.withdraw_library(conn, library_id, user, d.get("reason"))


@bp.route("/libraries/<int:library_id>/bypass", methods=("POST",))
@writer_required
@action
def bypass_library(conn, user, d, library_id):
    return A.bypass_library_gate(conn, library_id, user, d.get("gate"), d.get("reason"))


@bp.route("/automation/pause", methods=("POST",))
@admin_required
@action
def pause(conn, user, d):
    return A.set_paused(conn, user, True, d.get("reason"))


@bp.route("/automation/resume", methods=("POST",))
@admin_required
@action
def resume(conn, user, d):
    return A.set_paused(conn, user, False, d.get("reason"))


@bp.route("/automation/limits", methods=("POST",))
@admin_required
@action
def limits(conn, user, d):
    v = d.get("max_concurrent_runs")
    if isinstance(v, str):
        v = None if v.strip() == "" else (int(v) if v.strip().isdigit() else v)
    return A.set_max_concurrent_runs(conn, user, v)


@bp.route("/runs/launch", methods=("POST",))
@writer_required
@action
def launch_run(conn, user, d):
    ids = d.get("library_ids")
    if isinstance(ids, str):
        ids = [int(x) for x in ids.replace(",", " ").split() if x.isdigit()]
    return A.launch_run(conn, user, d.get("participant"), d.get("workflow"), d.get("reason"), ids or None)


@bp.route("/runs/<rid>/retry", methods=("POST",))
@writer_required
@action
def retry_run(conn, user, d, rid):
    return A.retry_run(conn, A.parse("r", rid), user)


@bp.route("/runs/<rid>/cancel", methods=("POST",))
@writer_required
@action
def cancel_run(conn, user, d, rid):
    return A.cancel_run(conn, A.parse("r", rid), user, d.get("reason"))


@bp.route("/tasks/<tid>/close", methods=("POST",))
@writer_required
@action
def close_task(conn, user, d, tid):
    return A.close_task(conn, A.parse("t", tid), user, d.get("reason"))
