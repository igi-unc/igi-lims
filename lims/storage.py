"""Where attachment bytes live.

* ``LocalStorage`` (default): files under ``ATTACHMENT_DIR``.
* ``SupabaseStorage``: a private bucket in Supabase Storage, used when the app runs on
  Vercel, whose filesystem does not persist between requests. Configured by
  LIMS_SUPABASE_URL, LIMS_SUPABASE_SERVICE_KEY and LIMS_STORAGE_BUCKET. The plain
  REST API is used so no SDK is needed; the service key never reaches the browser.

* ``GcsStorage``: a private Cloud Storage bucket, used on Cloud Run. Configured by
  LIMS_ATTACHMENT_BUCKET. Credentials come from the metadata server (the service's own
  account); STORAGE_EMULATOR_HOST points it at an emulator for tests, without credentials.

All expose ``put(rel, stream, content_type) -> (size, md5)`` and
``local_path(rel) -> path`` (a readable file on local disk; for Supabase a cached
download under the system temp directory, which is what the QC parsers need).
"""
import hashlib
import json
import os
import re
import tempfile
import urllib.parse
import urllib.request
import urllib.error

from flask import current_app


class LocalStorage:
    def __init__(self, root):
        self.root = root

    def put(self, rel, stream, content_type=None):
        full = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        h, size = hashlib.md5(), 0
        with open(full, "wb") as out:
            while True:
                chunk = stream.read(1 << 20)
                if not chunk:
                    break
                h.update(chunk); size += len(chunk); out.write(chunk)
        return size, h.hexdigest()

    def local_path(self, rel):
        return os.path.join(self.root, rel)


class SupabaseStorage:
    def __init__(self, url, service_key, bucket):
        self.url = url.rstrip("/")
        self.key = service_key
        self.bucket = bucket
        self._ensured = False
        self.cache = os.path.join(tempfile.gettempdir(), "igi-lims-attachments")

    def _req(self, method, path, data=None, content_type=None, ok=(200, 201)):
        req = urllib.request.Request(self.url + path, data=data, method=method)
        req.add_header("Authorization", "Bearer " + self.key)
        req.add_header("apikey", self.key)
        if content_type:
            req.add_header("Content-Type", content_type)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            if e.code in ok:
                return e.code, e.read()
            raise RuntimeError(f"Supabase Storage {method} {path}: HTTP {e.code} {e.read()[:200]!r}")

    def ensure_bucket(self):
        if self._ensured:
            return
        body = json.dumps({"id": self.bucket, "name": self.bucket, "public": False}).encode()
        self._req("POST", "/storage/v1/bucket", body, "application/json", ok=(200, 201, 409))   # 409: already exists
        self._ensured = True

    def put(self, rel, stream, content_type=None):
        self.ensure_bucket()
        data = stream.read()
        req = urllib.request.Request(f"{self.url}/storage/v1/object/{self.bucket}/{rel}", data=data, method="POST")
        req.add_header("Authorization", "Bearer " + self.key)
        req.add_header("apikey", self.key)
        req.add_header("Content-Type", content_type or "application/octet-stream")
        req.add_header("x-upsert", "true")
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                r.read()
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Supabase Storage upload failed: HTTP {e.code} {e.read()[:200]!r}")
        return len(data), hashlib.md5(data).hexdigest()

    def get(self, rel):
        _, data = self._req("GET", f"/storage/v1/object/{self.bucket}/{rel}")
        return data

    def local_path(self, rel):
        full = os.path.join(self.cache, rel)
        if not os.path.exists(full):
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb") as out:
                out.write(self.get(rel))
        return full


class GcsStorage:
    """Cloud Storage JSON API over plain HTTP, like SupabaseStorage: no SDK."""
    METADATA_TOKEN = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"

    def __init__(self, bucket, emulator=None):
        self.bucket = bucket
        self.base = (emulator.rstrip("/") if emulator else "https://storage.googleapis.com")
        if emulator and not emulator.startswith("http"):
            self.base = "http://" + emulator.rstrip("/")
        self.emulator = bool(emulator)
        self.cache = os.path.join(tempfile.gettempdir(), "igi-lims-attachments")
        self._token, self._expires = None, 0

    def _auth(self, req):
        if self.emulator:
            return
        import time
        if not self._token or time.time() > self._expires - 60:
            meta = urllib.request.Request(self.METADATA_TOKEN, headers={"Metadata-Flavor": "Google"})
            with urllib.request.urlopen(meta, timeout=10) as r:
                tok = json.loads(r.read())
            self._token, self._expires = tok["access_token"], time.time() + int(tok.get("expires_in", 300))
        req.add_header("Authorization", "Bearer " + self._token)

    def _object(self, rel):
        return urllib.parse.quote(rel, safe="")

    def put(self, rel, stream, content_type=None):
        data = stream.read()
        md5 = hashlib.md5(data)
        url = f"{self.base}/upload/storage/v1/b/{self.bucket}/o?uploadType=media&name={self._object(rel)}"
        req = urllib.request.Request(url, data=data, method="POST")
        req.add_header("Content-Type", content_type or "application/octet-stream")
        # The bucket checks the bytes it received against this hash and refuses a corrupt upload.
        import base64
        req.add_header("x-goog-hash", "md5=" + base64.b64encode(md5.digest()).decode())
        self._auth(req)
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                r.read()
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Cloud Storage upload failed: HTTP {e.code} {e.read()[:200]!r}")
        return len(data), md5.hexdigest()

    def get(self, rel):
        req = urllib.request.Request(f"{self.base}/storage/v1/b/{self.bucket}/o/{self._object(rel)}?alt=media")
        self._auth(req)
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Cloud Storage download failed: HTTP {e.code} {e.read()[:200]!r}")

    def local_path(self, rel):
        full = os.path.join(self.cache, self.bucket, rel)
        if not os.path.exists(full):
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full + ".part", "wb") as out:
                out.write(self.get(rel))
            os.replace(full + ".part", full)
        return full


def backend():
    cfg = current_app.config
    if cfg.get("ATTACHMENT_BUCKET"):
        return GcsStorage(cfg["ATTACHMENT_BUCKET"], cfg.get("STORAGE_EMULATOR_HOST"))
    if cfg.get("SUPABASE_URL") and cfg.get("SUPABASE_SERVICE_KEY"):
        return SupabaseStorage(cfg["SUPABASE_URL"], cfg["SUPABASE_SERVICE_KEY"], cfg.get("STORAGE_BUCKET") or "lims-attachments")
    return LocalStorage(cfg["ATTACHMENT_DIR"])


GS_URI = re.compile(r"^gs://([a-z0-9][a-z0-9._-]{1,61}[a-z0-9])/(.+)$")


def read_run_file(uri, max_bytes=4 << 20):
    """A small file a runner wrote (a run's live view), from config RUN_FILES: "gcs" or a local directory of
    <bucket>/<path> copies. None when it is not there (yet), when RUN_FILES is unset, or when it is too big."""
    where = current_app.config.get("RUN_FILES")
    m = GS_URI.match(uri or "")
    if not where or not m or ".." in m.group(2).split("/"):
        return None
    bucket, name = m.groups()
    if where != "gcs":
        path = os.path.join(where, bucket, *name.split("/"))
        if not os.path.isfile(path) or os.path.getsize(path) > max_bytes:
            return None
        with open(path, "rb") as fh:
            return fh.read()
    g = GcsStorage(bucket, current_app.config.get("STORAGE_EMULATOR_HOST"))
    req = urllib.request.Request(f"{g.base}/storage/v1/b/{bucket}/o/{g._object(name)}?alt=media")
    g._auth(req)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            data = r.read(max_bytes + 1)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise RuntimeError("the LIMS may not read this run's files" if e.code == 403 else f"Cloud Storage read failed: HTTP {e.code}")
    return data if len(data) <= max_bytes else None
