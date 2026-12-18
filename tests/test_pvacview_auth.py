"""/pvacview-auth (lims/views/pvacview.py): the proxy in front of the LIMS asks it about every pVACview request, and
passes the request on only for logged-in people, with an ID token for the pVACview service."""
import http.server
import threading

import pytest

from conftest import login
from lims.auth import create_user
from lims.db import get_db
from lims.views import pvacview

AUDIENCE = "https://example-pvacview.a.run.app"
PAGE = "/pvacview/?run=P101/immunonx/wrk-000013&class=II"


@pytest.fixture
def metadata(monkeypatch):
    """A metadata server that hands out numbered ID tokens and remembers what it was asked."""
    asked = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append((self.path, self.headers.get("Metadata-Flavor")))
            body = f"token-{len(asked)}".encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("GCE_METADATA_HOST", f"127.0.0.1:{server.server_port}")
    monkeypatch.setattr(pvacview, "_cache", {})
    yield asked
    server.shutdown()


def _ask(client, uri=PAGE, **headers):
    return client.get("/pvacview-auth", headers={"X-Forwarded-Method": "GET", "X-Forwarded-Uri": uri, **headers})


def test_without_a_pvacview_service_there_is_nothing_to_ask(client):
    login(client, "vic")
    assert _ask(client).status_code == 404


def test_a_logged_in_person_gets_through_with_a_token_for_pvacview(app, client, metadata, capsys):
    app.config["PVACVIEW_AUDIENCE"] = AUDIENCE
    login(client, "vic")
    r = _ask(client)
    assert r.status_code == 204
    assert r.headers["X-Pvacview-Authorization"] == "Bearer token-1"
    assert r.headers["Cache-Control"] == "no-store"
    path, flavor = metadata[0]
    assert flavor == "Google" and "audience=https%3A%2F%2Fexample-pvacview.a.run.app" in path and "format=full" in path
    assert '"user": "vic"' in capsys.readouterr().out          # opening a run is logged
    # the page's scripts, styles and websocket reuse the token
    assert _ask(client, "/pvacview/shared/shiny.min.js").headers["X-Pvacview-Authorization"] == "Bearer token-1"
    assert len(metadata) == 1
    assert "pVACview opened" not in capsys.readouterr().out


def test_someone_not_logged_in_is_sent_to_log_in_and_back(app, client, metadata):
    app.config["PVACVIEW_AUDIENCE"] = AUDIENCE
    r = _ask(client)
    assert r.status_code == 302
    assert "/login?next=/pvacview/?run%3DP101/immunonx/wrk-000013%26class%3DII" in r.headers["Location"]
    assert "X-Pvacview-Authorization" not in r.headers and metadata == []
    # a websocket or a form post cannot follow a redirect
    assert _ask(client, "/pvacview/websocket/", **{"X-Forwarded-Upgrade": "websocket"}).status_code == 401
    assert client.get("/pvacview-auth", headers={"X-Forwarded-Method": "POST",
                                                 "X-Forwarded-Uri": "/pvacview/session/x/upload"}).status_code == 401
    # and the login page sends people only back into pVACview
    assert "next=/pvacview/" in _ask(client, "https://elsewhere.example/").headers["Location"]


def test_a_print_station_cannot_open_pvacview(app, client, metadata):
    app.config["PVACVIEW_AUDIENCE"] = AUDIENCE
    with app.app_context():
        create_user(get_db(), "station", "Print station", "PS", "password1", "printer")
        get_db().commit()
    login(client, "station")
    r = _ask(client)
    assert r.status_code in (302, 403) and "X-Pvacview-Authorization" not in r.headers
    assert metadata == []
