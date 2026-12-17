"""The worker's API (igi-automaton contracts/openapi/lims-automation.yaml).

Write token only (LIMS_API_WRITE_TOKEN in X-Api-Token), for reads as well as writes. A browser session is refused
even for an admin: these endpoints make worker moves without a person's reason, so a person must use the
session-only actions in lims/views/automation.py, which record who did what and why.
"""
import functools
import hmac
import os

from flask import Blueprint, current_app, jsonify, request

from .. import automation as A
from ..db import get_db

bp = Blueprint("automation_api", __name__, url_prefix="/api")


def worker_token(view):
    @functools.wraps(view)
    def wrapped(**kw):
        token = os.environ.get("LIMS_API_WRITE_TOKEN")
        given = request.headers.get("X-Api-Token") or ""
        if not token:
            return jsonify({"error": "automation API disabled: no write token configured"}), 403
        if not hmac.compare_digest(given.encode(), token.encode()):
            return jsonify({"error": "unauthorised: the automation API takes the write token only"}), 401
        conn = get_db()
        try:
            out = view(conn, **kw)
            conn.commit()
            return out
        except A.Invalid as e:
            conn.rollback()
            return jsonify({"error": "invalid request", "problems": e.problems}), 400
        except A.Conflict as e:
            conn.rollback()
            if "existing_run_id" in e.extra:
                return jsonify({"error": str(e), **e.extra}), 409
            return jsonify({"error": str(e)}), 409
        except A.NotFound as e:
            conn.rollback()
            return jsonify({"error": str(e)}), 404
        except Exception:
            conn.rollback()
            raise
    return wrapped


def _body():
    d = request.get_json(silent=True)
    if not isinstance(d, dict):
        raise A.Invalid("the body must be a JSON object")
    return d


def _states(name="state"):
    raw = request.args.get(name)
    return [s for s in raw.split(",") if s] if raw else []


@bp.route("/deliveries", methods=("POST",))
@worker_token
def create_delivery(conn):
    d, created = A.create_or_fetch_delivery(conn, _body())
    return jsonify(d), 201 if created else 200


@bp.route("/deliveries")
@worker_token
def list_deliveries(conn):
    states = _states()
    bad = [s for s in states if s not in A.DELIVERY_STATES]
    if bad:
        raise A.Invalid("unknown delivery state: " + ", ".join(bad))
    return jsonify({"deliveries": A.list_deliveries(conn, states)})


@bp.route("/deliveries/<did>")
@worker_token
def get_delivery(conn, did):
    return jsonify(A.delivery_detail(conn, A.parse("d", did)))


@bp.route("/deliveries/<did>", methods=("PATCH",))
@worker_token
def patch_delivery(conn, did):
    return jsonify(A.set_delivery_state(conn, A.parse("d", did), _body()))


@bp.route("/deliveries/<did>/files", methods=("PUT",))
@worker_token
def put_files(conn, did):
    return jsonify(A.upsert_files(conn, A.parse("d", did), _body()))


@bp.route("/deliveries/<did>/proposals", methods=("PUT",))
@worker_token
def put_proposals(conn, did):
    return jsonify({"libraries": A.put_proposals(conn, A.parse("d", did), _body())})


@bp.route("/participants/<participant>/libraries")
@worker_token
def participant_libraries(conn, participant):
    return jsonify(A.participant_libraries(conn, participant))


@bp.route("/libraries")
@worker_token
def list_libraries(conn):
    return jsonify({"libraries": A.list_libraries(conn, _states())})


@bp.route("/libraries/<int:library_id>", methods=("PATCH",))
@worker_token
def patch_library(conn, library_id):
    return jsonify(A.set_library_state(conn, library_id, _body()))


@bp.route("/runs", methods=("POST",))
@worker_token
def create_run(conn):
    return jsonify(A.create_run(conn, _body())), 201


@bp.route("/runs")
@worker_token
def list_runs(conn):
    return jsonify({"runs": A.list_runs(conn, _states(), request.args.get("participant"), request.args.get("workflow"))})


@bp.route("/runs/<rid>")
@worker_token
def get_run(conn, rid):
    return jsonify(A.run_dict(conn, A._run_row(conn, A.parse("r", rid))))


@bp.route("/runs/<rid>", methods=("PATCH",))
@worker_token
def patch_run(conn, rid):
    return jsonify(A.update_run(conn, A.parse("r", rid), _body()))


@bp.route("/runs/<rid>/summary", methods=("PUT",))
@worker_token
def put_run_summary(conn, rid):
    from .. import results
    return jsonify(results.put(conn, A.parse("r", rid), _body()))


@bp.route("/tasks", methods=("POST",))
@worker_token
def open_task(conn):
    t, created = A.open_task(conn, _body())
    return jsonify(t), 201 if created else 200


@bp.route("/tasks")
@worker_token
def list_tasks(conn):
    return jsonify({"tasks": A.list_tasks(conn, request.args.get("state"))})


@bp.route("/tasks/<tid>", methods=("PATCH",))
@worker_token
def patch_task(conn, tid):
    return jsonify(A.update_task(conn, A.parse("t", tid), _body()))


@bp.route("/notifications")
@worker_token
def list_notifications(conn):
    return jsonify({"notifications": A.list_notifications(conn, request.args.get("state"))})


@bp.route("/notifications", methods=("POST",))
@worker_token
def claim_notification(conn):
    base = os.environ.get("LIMS_PUBLIC_URL") or current_app.config.get("PUBLIC_URL") or request.url_root
    n, created = A.claim_notification(conn, _body(), base)
    return jsonify(n), 201 if created else 200


@bp.route("/notifications/<nid>", methods=("PATCH",))
@worker_token
def patch_notification(conn, nid):
    return jsonify(A.report_notification(conn, A.parse("n", nid), _body()))


@bp.route("/automation/plans")
@worker_token
def automation_plans(conn):
    from .. import groups as G
    return jsonify({"plans": G.plans(conn)})


@bp.route("/automation/state")
@worker_token
def automation_state(conn):
    return jsonify(A.automation_state(conn))
