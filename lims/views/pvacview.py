"""pVACview through the LIMS (igi-automaton services/lims-front).

On Cloud Run a small proxy sits in front of the LIMS. It asks /pvacview-auth about every request for /pvacview/...
and passes the request on to the pVACview service only when the answer is 2xx, carrying the Authorization header
given here: an ID token for the pVACview service, from the LIMS service's own identity. pVACview has no sign-in
of its own, so this is what lets people open it with their LIMS login. The proxy refuses /pvacview-auth from
browsers; the token never reaches them.
"""
import json
import os
import threading
import time
import urllib.parse
import urllib.request

from flask import Blueprint, Response, abort, current_app, g, redirect, request, url_for

bp = Blueprint("pvacview", __name__)

PREFIX = "/pvacview/"
TOKEN_SECONDS = 3600          # Google ID tokens last an hour
_lock = threading.Lock()
_cache = {}                   # audience -> (token, expires)


def _metadata_host():
    return os.environ.get("GCE_METADATA_HOST") or "metadata.google.internal"


def id_token(audience):
    """An ID token for `audience` from the metadata server, reused until five minutes before it expires."""
    with _lock:
        tok, expires = _cache.get(audience, (None, 0))
        if tok and time.time() < expires - 300:
            return tok
        url = (f"http://{_metadata_host()}/computeMetadata/v1/instance/service-accounts/default/identity?"
               + urllib.parse.urlencode({"audience": audience, "format": "full"}))
        with urllib.request.urlopen(urllib.request.Request(url, headers={"Metadata-Flavor": "Google"}), timeout=10) as r:
            tok = r.read().decode().strip()
        _cache[audience] = (tok, time.time() + TOKEN_SECONDS)
        return tok


@bp.route("/pvacview-auth")
def check():
    audience = current_app.config.get("PVACVIEW_AUDIENCE")
    if not audience:
        abort(404)
    original = request.headers.get("X-Forwarded-Uri") or PREFIX
    if not original.startswith(PREFIX):
        original = PREFIX
    if g.user is None:
        # a websocket (the proxy names it in X-Forwarded-Upgrade) or a form post cannot follow a redirect
        if request.headers.get("X-Forwarded-Method", "GET") != "GET" or request.headers.get("X-Forwarded-Upgrade"):
            abort(401)
        return redirect(url_for("auth.login", next=original))
    if g.user["role"] not in ("admin", "user", "viewer"):
        abort(403)
    page = urllib.parse.urlsplit(original)
    run = urllib.parse.parse_qs(page.query).get("run")
    if page.path == PREFIX and run:
        # who opened which run, in the service log (the audit table records writes)
        print(json.dumps({"severity": "INFO", "message": "pVACview opened",
                          "user": g.user["username"], "run": run[0]}), flush=True)
    resp = Response(status=204)
    resp.headers["X-Pvacview-Authorization"] = "Bearer " + id_token(audience)
    resp.headers["Cache-Control"] = "no-store"
    return resp
