"""Cloud Storage attachment backend, against a minimal in-process stand-in for the JSON API."""
import base64
import hashlib
import io
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from lims import storage


class FakeGcs(BaseHTTPRequestHandler):
    objects = {}

    def log_message(self, *a):
        pass

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        bucket = u.path.split("/b/")[1].split("/")[0]
        data = self.rfile.read(int(self.headers["Content-Length"]))
        want = self.headers.get("x-goog-hash", "")
        if want and want != "md5=" + base64.b64encode(hashlib.md5(data).digest()).decode():
            self.send_response(400); self.end_headers(); return
        self.objects[(bucket, q["name"][0])] = data
        self.send_response(200); self.end_headers(); self.wfile.write(b"{}")

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        bucket, name = u.path.split("/b/")[1].split("/o/")
        data = self.objects.get((bucket, urllib.parse.unquote(name)))
        if data is None:
            self.send_response(404); self.end_headers(); return
        self.send_response(200); self.end_headers(); self.wfile.write(data)


@pytest.fixture
def fake_gcs():
    FakeGcs.objects = {}
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeGcs)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_gcs_backend_is_chosen_when_a_bucket_is_configured(app, fake_gcs):
    app.config.update(ATTACHMENT_BUCKET="example-igi-lims-attachments", STORAGE_EMULATOR_HOST=fake_gcs)
    with app.app_context():
        assert isinstance(storage.backend(), storage.GcsStorage)


def test_gcs_round_trip(app, fake_gcs, tmp_path, monkeypatch):
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
    gcs = storage.GcsStorage("example-igi-lims-attachments", fake_gcs)
    body = b"Qubit export\n1,2,3\n"
    size, md5 = gcs.put("shared/7_qubit export.csv", io.BytesIO(body), "text/csv")
    assert (size, md5) == (len(body), hashlib.md5(body).hexdigest())
    assert FakeGcs.objects[("example-igi-lims-attachments", "shared/7_qubit export.csv")] == body
    path = gcs.local_path("shared/7_qubit export.csv")
    assert open(path, "rb").read() == body


def test_gcs_upload_through_the_app(alice, app, fake_gcs):
    app.config.update(ATTACHMENT_BUCKET="example-igi-lims-attachments", STORAGE_EMULATOR_HOST=fake_gcs)
    from lims import attachments
    from werkzeug.datastructures import FileStorage
    with app.test_request_context():
        from flask import g
        from lims.db import get_db
        g.user = {"username": "alice"}
        row = attachments.save(get_db(), FileStorage(io.BytesIO(b"abc"), filename="run.csv", content_type="text/csv"))
    assert row["md5"] == hashlib.md5(b"abc").hexdigest()
    assert any(k[1].endswith("_run.csv") for k in FakeGcs.objects)


def test_cloud_run_refuses_the_placeholder_secret_key():
    from lims import create_app
    with pytest.raises(RuntimeError):
        create_app({"ON_CLOUD_RUN": True, "SECRET_KEY": "change-me-before-deploying"})
