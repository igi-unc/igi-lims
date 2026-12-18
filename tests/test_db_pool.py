"""lims/db.py: one PostgreSQL pool per process, even when a burst of requests reaches a fresh instance at once."""
import sys
import threading
import time
import types

from lims import db


def test_threads_starting_together_share_one_pool(monkeypatch):
    made = []

    class SlowPool:
        def __init__(self, conninfo, **kw):
            time.sleep(0.05)                       # opening a pool takes a moment: long enough for a race
            self.conninfo = conninfo
            made.append(self)

    monkeypatch.setitem(sys.modules, "psycopg_pool", types.SimpleNamespace(ConnectionPool=SlowPool))
    monkeypatch.setattr(db, "_pool", None)
    url = "postgresql://lims@db.example/lims?sslmode=require"
    got = []
    threads = [threading.Thread(target=lambda: got.append(db._pg_pool(url))) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(made) == 1 and all(p is made[0] for p in got)
