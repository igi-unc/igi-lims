"""Queue tasks: a person assigns, takes, snoozes, notes, pings and closes them; Slack notices wait in the outbox."""
import pytest

from conftest import login
from lims.db import get_db

TOKEN = {"X-Api-Token": "worker-write"}


@pytest.fixture
def worker(app, monkeypatch):
    monkeypatch.setenv("LIMS_API_WRITE_TOKEN", "worker-write")
    monkeypatch.setenv("LIMS_API_TOKEN", "reader")
    monkeypatch.setenv("LIMS_PUBLIC_URL", "https://lims.example.org")
    with app.app_context():
        db = get_db()
        db.execute("UPDATE account SET slack_user_id='U0EXAMPLE1' WHERE username='alice'")
        db.execute("UPDATE account SET slack_user_id='U0EXAMPLE2' WHERE username='bob'")
        db.commit()
    return app.test_client()


def _open(worker, kind="delivery_incomplete", subject=None, key=None, roles=("admins",)):
    subject = subject or {"type": "delivery", "id": "dlv-000042"}
    r = worker.post("/api/tasks", json={"kind": kind, "subject": subject, "dedupe_key": key or f"{kind}:{subject['id']}",
                                        "assignee_roles": list(roles)}, headers=TOKEN)
    assert r.status_code == 201, r.get_json()
    return r.get_json()["task_id"]


def _outbox(worker):
    return worker.get("/api/notifications?state=claimed", headers=TOKEN).get_json()["notifications"]


def test_assign_take_snooze_note_ping_and_close(app, worker, alice):
    tid = _open(worker)
    t = worker.get("/api/tasks?state=open", headers=TOKEN).get_json()["tasks"][0]
    assert t["owner"] is None and t["snoozed_until"] is None

    # assigning to someone else mentions them, in the task's thread, linking to the task page
    r = alice.post(f"/tasks/{tid}/assign", json={"owner": "bob"})
    assert r.status_code == 200 and r.get_json()["owner"] == "bob"
    [n] = _outbox(worker)
    assert n["template"] == "task_assigned" and n["mentions"] == ["U0EXAMPLE2"] and n["thread_key"] == f"task:{tid}"
    assert n["link"] == f"https://lims.example.org/tasks/{tid}"
    assert alice.post(f"/tasks/{tid}/assign", json={"owner": "vic"}).status_code == 400      # a viewer cannot own tasks
    assert alice.post(f"/tasks/{tid}/assign", json={"owner": "nobody-here"}).status_code == 400
    # taking it yourself records the owner but sends nobody a message
    assert alice.post(f"/tasks/{tid}/assign", json={"owner": "alice"}).get_json()["owner"] == "alice"
    assert len(_outbox(worker)) == 1

    # a ping mentions the owner, at most once an hour
    assert alice.post(f"/tasks/{tid}/ping", json={}).status_code == 200
    ping = _outbox(worker)[-1]
    assert ping["template"] == "task_ping" and ping["mentions"] == ["U0EXAMPLE1"]
    r = alice.post(f"/tasks/{tid}/ping", json={})
    assert r.status_code == 409 and "ping it again after" in r.get_json()["error"]

    # snoozed: off the Queue and its badge, listed as snoozed; waking brings it back
    r = alice.post(f"/tasks/{tid}/snooze", json={"hours": "24", "reason": "vendor re-uploads tomorrow"})
    assert r.status_code == 200 and r.get_json()["snoozed_until"]
    q = alice.get("/queue/data.json").get_json()
    assert q["tasks"] == [] and [x["task_id"] for x in q["snoozed"]] == [tid] and q["count"] == 0
    assert alice.post(f"/tasks/{tid}/snooze", json={"hours": "9999"}).status_code == 400
    assert alice.post(f"/tasks/{tid}/snooze", json={"hours": "0"}).get_json()["snoozed_until"] is None
    assert [x["task_id"] for x in alice.get("/queue/data.json").get_json()["tasks"]] == [tid]

    # notes
    assert alice.post(f"/tasks/{tid}/notes", json={"body": "  "}).status_code == 400
    assert alice.post(f"/tasks/{tid}/notes", json={"body": "emailed the vendor"}).get_json()["notes"][-1]["body"] == "emailed the vendor"

    # the task page shows the notes, the waiting Slack messages and the history
    page = alice.get(f"/tasks/{tid}").get_data(as_text=True)
    for text in ("emailed the vendor", "Snoozed until", "vendor re-uploads tomorrow", "task assigned", "waiting to be posted",
                 "assigned to bob", "pinged on Slack", "woken"):
        assert text in page, text

    # closing keeps the reason as a note and in the audit log; actions on a closed task are refused
    assert alice.post(f"/tasks/{tid}/close", json={"reason": "vendor re-sent the file"}).get_json()["state"] == "closed"
    assert alice.post(f"/tasks/{tid}/assign", json={"owner": "bob"}).status_code == 409
    assert alice.post(f"/tasks/{tid}/ping", json={}).status_code == 409
    page = alice.get(f"/tasks/{tid}").get_data(as_text=True)
    assert "Closed: vendor re-sent the file" in page and "closed" in page
    with app.app_context():
        a = get_db().execute("SELECT username, reason FROM audit_log WHERE table_name='task' AND action='close'").fetchone()
    assert a["username"] == "alice" and a["reason"] == "vendor re-sent the file"

    # the worker reports a posted notice as before
    n = _outbox(worker)[0]
    assert worker.patch(f"/api/notifications/{n['notification_id']}", json={"state": "sent", "slack_ts": "1733670000.000100"},
                        headers=TOKEN).status_code == 200
    assert len(_outbox(worker)) == 1
    assert worker.get("/api/notifications?state=sent", headers=TOKEN).status_code == 400


def test_a_ping_without_an_owner_mentions_the_assignees(app, worker, alice):
    tid = _open(worker, roles=("confirmers",))
    assert alice.post(f"/tasks/{tid}/ping", json={}).status_code == 200
    assert _outbox(worker)[-1]["mentions"] == ["U0EXAMPLE1", "U0EXAMPLE2"]


def test_task_actions_need_a_person_who_can_act(app, worker, client):
    tid = _open(worker)
    for path, body in (("assign", {"owner": "bob"}), ("snooze", {"hours": "4"}), ("notes", {"body": "x"}), ("ping", {})):
        r = worker.post(f"/tasks/{tid}/{path}", json=body, headers=TOKEN)        # the token is not a session
        assert r.status_code in (302, 401, 403), path
    login(client, "vic")                                                         # a viewer sees but cannot act
    assert client.post(f"/tasks/{tid}/assign", json={"owner": "bob"}).status_code in (302, 403)
    page = client.get(f"/tasks/{tid}").get_data(as_text=True)
    assert f"Task {tid}" in page and "Take it" not in page
    assert "Take it" not in client.get("/queue/").get_data(as_text=True)


def test_each_kind_links_to_where_it_is_fixed(app, worker, alice):
    stale = _open(worker, "delivery_incomplete", {"type": "delivery", "id": "dlv-000042"})
    q = alice.get("/queue/").get_data(as_text=True)
    assert "/queue/#delivery-dlv-000042" in q and f'href="/tasks/{stale}"' in q and "Take it" in q
    r = alice.get("/deliveries/dlv-000042")
    assert r.status_code == 302 and r.headers["Location"].endswith("/queue/#delivery-dlv-000042")
    assert alice.get("/deliveries/nope").status_code == 404
    assert alice.get("/tasks/tsk-999999").status_code == 404
    _open(worker, "duplicate_library_type", {"type": "participant", "id": "P101"}, key="duplicate_library_type:p101:ad-wes-tumor",
          roles=("confirmers",))
    assert 'href="/participants/P101"' in alice.get("/queue/").get_data(as_text=True)
