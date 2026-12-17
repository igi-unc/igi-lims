"""Record IDs: dlv-, tsk-, byp-, png-, wrk-, lib- (2026-12-16). IDs written before then are rewritten once, except in
the audit log, and the older forms still resolve."""
from lims import automation as A
from lims import db as D
from lims.db import get_db


def test_new_prefixes_and_old_ones_still_parse():
    assert [A.fmt(k, 42) for k in ("d", "t", "b", "n", "r", "lib")] == \
        ["dlv-000042", "tsk-000042", "byp-000042", "png-000042", "wrk-000042", "lib-000042"]
    assert A.parse("r", "wrk-000010") == A.parse("r", "r-000010") == 10
    assert A.parse("d", "dlv-000001") == A.parse("d", "d-0001") == 1
    for bad in ("x-000010", "wrk-", "dlv-000001"):
        try:
            A.parse("r", bad)
        except A.NotFound as e:
            assert "workflow run" in str(e)
        else:
            raise AssertionError(bad)


def test_old_ids_in_stored_text():
    assert D.new_ids("run_failed:r-000003") == "run_failed:wrk-000003"
    assert D.new_ids("identity_failed:14:r-000008") == "identity_failed:14:wrk-000008"
    assert D.new_ids('["b-000001", "b-000012"]') == '["byp-000001", "byp-000012"]'
    assert D.new_ids("d-0002") == "dlv-000002"
    for same in ("igi-r-000009-1", "wrk-000003", "SQ00014", "P105", "L14", None, ""):
        assert D.new_ids(same) == same


def test_stored_ids_are_rewritten_once_and_the_audit_log_kept(app):
    with app.app_context():
        c = get_db()
        c.execute("INSERT INTO task(kind, subject_type, subject_id, dedupe_key, assignee_roles, created_by) "
                  "VALUES ('run_failed','run','r-000003','run_failed:r-000003','[]','worker')")
        c.execute("INSERT INTO task(kind, subject_type, subject_id, dedupe_key, assignee_roles, created_by) "
                  "VALUES ('confirm_delivery','delivery','d-0002','confirm_delivery:d-0002','[]','worker')")
        c.execute("INSERT INTO audit_log(username, table_name, record_id, action) VALUES ('worker','workflow_run','r-000003','update')")
        D._rename_ids(c)
        D._rename_ids(c)                                    # a second start changes nothing
        rows = [tuple(r) for r in c.execute("SELECT subject_id, dedupe_key FROM task ORDER BY id")]
        assert rows == [("wrk-000003", "run_failed:wrk-000003"), ("dlv-000002", "confirm_delivery:dlv-000002")]
        assert c.execute("SELECT record_id FROM audit_log WHERE username='worker'").fetchone()[0] == "r-000003"
