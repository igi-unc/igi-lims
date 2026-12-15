"""Queue (WP3): what waits on a person, with actions for writers only; and the QC menu's Sample QC tab."""
import io
import os

from conftest import login, make_root, derive, sid
from lims.db import get_db
from test_automation_api import READS, TOKEN, confirm, files, ready_delivery, tubes, worker  # noqa: F401  (fixtures)
from test_qc import FX, TUM


def test_queue_shows_a_delivery_to_confirm(app, worker, client, tubes):
    ids = ready_delivery(worker, tubes)
    login(client, "bob")
    page = client.get("/queue/").get_data(as_text=True)
    assert 'data-delivery="dlv-000001"' in page and "Confirm delivery dlv-000001" in page
    for name in READS:
        assert name in page
    assert "1 other file" in page                                    # report.pdf needs nothing
    assert page.count('class="qd-set"') == 2                          # R1 + R2 of each library in one row
    # the worker's guess, under its participant; with no submission recorded, its tube and type prefill the row
    assert f'value="lib:{ids[0]}" data-participant="P101" data-new="1" data-lims="{tubes["DNA"]}" data-type="ad-wes-tumor" selected' in page
    assert '<optgroup label="P101">' in page and "proposed, no submission recorded" in page
    assert 'Queue <span class="badge q-badge">1</span>' in page
    assert "queue.js" in page

    q = client.get("/queue/data.json").get_json()
    [d] = q["deliveries"]
    assert [[f["name"] for f in st["files"]] for st in d["sets"]] == [READS[:2], READS[2:]]
    assert [st["choice"] for st in d["sets"]] == [f"lib:{ids[0]}", f"lib:{ids[1]}"]
    assert d["participants"] == ["P101"] and d["other_files"] == 1 and d["reads_files"] == 4
    new = [o for g in d["choices"] for o in g["options"] if o.get("new")]
    assert [o["value"] for o in new] == [f"lib:{ids[0]}", f"lib:{ids[1]}"]   # no submission recorded: tube + type needed
    assert q["count"] == 1 and "ad-wes-tumor" in q["library_types"]

    # the page's confirm posts this; afterwards the queue is empty
    assert confirm(client, tubes, ids).status_code == 200
    assert client.get("/queue/data.json").get_json()["count"] == 0
    assert "Nothing is waiting." in client.get("/queue/").get_data(as_text=True)


def test_read_sets():
    from lims.dashboard import read_set
    assert read_set("d/SQ00012_S1_L001_R1_001.fastq.gz") == read_set("d/SQ00012_S1_L001_R2_001.fastq.gz") \
        == read_set("d/SQ00012_S1_L001_I1_001.fastq.gz")
    assert read_set("d/sample_1_R1.fastq.gz") == read_set("d/sample_1_R2.fastq.gz") != read_set("d/sample_2_R1.fastq.gz")
    assert read_set("d/s_1.fq.gz") == read_set("d/s_2.fq.gz")
    assert read_set("d/movie.hifi_reads.bam") == "movie.hifi_reads.bam"


def test_a_delivery_for_two_participants(app, worker, client, tubes, alice):
    """Choices are grouped by participant; waiting libraries of every participant are offered."""
    from conftest import new_collection, add_tubes
    with app.app_context():
        conn = get_db()
        conn.execute("INSERT INTO participant(participant_id, cohort_code, unc_number, site_code) VALUES ('P102','MP','317','UNC')")
        conn.commit()
    cid = new_collection(alice, participant_id="P102")
    assert isinstance(cid, int), cid
    add_tubes(alice, cid)
    derive(alice, _tube(app, "P102", "CPU"), fraction="TUM", material="RNA")
    rna2 = _tube(app, "P102", "RNA", serial=True)
    login(client, "bob")
    r = client.post("/submissions", json={"facility": "HTSF", "libraries": [{"lims_number": rna2, "library_type": "ar-rna-tumor"}]})
    assert r.status_code == 200, r.get_json()
    ids = ready_delivery(worker, tubes)
    q = client.get("/queue/data.json").get_json()
    [d] = q["deliveries"]
    assert [g["participant"] for g in d["choices"]] == ["P101", "P102", "No participant yet"]
    p102 = d["choices"][1]["options"]
    assert len(p102) == 1 and "submitted, waiting for data" in p102[0]["label"]
    page = client.get("/queue/").get_data(as_text=True)
    assert '<optgroup label="P102">' in page

    # the unsubmitted proposal's files go to P102's waiting library instead
    body = {"libraries": [
        {"library_id": ids[0], "files": [f"batch-1/{READS[0]}", f"batch-1/{READS[1]}"]},
        {"library_id": int(p102[0]["value"][4:]), "files": [f"batch-1/{READS[2]}", f"batch-1/{READS[3]}"]}]}
    r = client.post("/deliveries/dlv-000001/confirm", json=body)
    assert r.status_code == 200, r.get_json()


def _tube(app, participant, material, serial=False):
    with app.app_context():
        r = get_db().execute("SELECT sample_id, serial FROM sample WHERE participant_id=? AND material_code=? "
                             "ORDER BY serial LIMIT 1", (participant, material)).fetchone()
    return f"{r['serial']:06d}" if serial else r["sample_id"]


def test_viewers_see_the_queue_without_actions(app, worker, client, tubes):
    ready_delivery(worker, tubes)
    login(client, "vic")
    page = client.get("/queue/").get_data(as_text=True)
    assert 'data-delivery="dlv-000001"' in page and "can see the queue but not act on it" in page
    assert "qd-confirm" not in page and "queue.js" not in page and " disabled" in page


def test_sample_qc_tab(app, alice, tmp_path):
    page = alice.get("/qc/").get_data(as_text=True)
    assert "Sample QC" in page and "Sequencing QC" in page and "No instrument results" in page
    assert 'href="/qc/import"' in page                                # import lives on the QC page now
    app.config["ATTACHMENT_DIR"] = str(tmp_path)
    make_root(alice)
    derive(alice, sid("PF", "PFM", "CPU"), fraction="TUM", material="CPU")
    with open(os.path.join(FX, "countess3_synthetic.csv"), "rb") as f:
        r = alice.post("/qc/import", data={"file": (io.BytesIO(f.read()), "countess3_synthetic.csv"), "instrument": ""},
                       content_type="multipart/form-data")
    alice.post(r.headers["Location"], data={"tube_0": TUM, "use_0_viability_pct": "1",
                                            "use_0_concentration_cells_ml": "1", "use_0_count_method": "1"})
    page = alice.get("/qc/").get_data(as_text=True)
    assert "Viability (%)" in page and "86.2" in page and "Countess" in page and "Cells/mL" in page
    assert "RIN" not in page                                          # only columns that have values
    assert "86.2" not in alice.get("/qc/?participant=P999").get_data(as_text=True)
    seq = alice.get("/seq-qc/").get_data(as_text=True)
    assert 'aria-current="page">Sequencing QC' in seq and "Sample QC</a>" in seq


def test_a_failed_run_can_be_retried_from_the_queue(app, worker, client, tubes):
    ids = ready_delivery(worker, tubes)
    login(client, "bob")
    assert confirm(client, tubes, ids).status_code == 200
    from lims import automation as A
    with app.app_context():
        key = A.idempotency_key("qc", "1.0.0-dev", ids, {})
    r = worker.post("/api/runs", json={"workflow": "qc", "version": "1.0.0-dev", "runner": "raft", "participant": "P101",
                                       "input_library_ids": ids, "idempotency_key": key, "params": {}, "bypass_ids": []},
                    headers=TOKEN)
    rid = r.get_json()["run_id"]
    worker.patch(f"/api/runs/{rid}", json={"state": "running", "batch_job_id": "igi-r-1", "started": "2026-12-10T12:00:00Z"},
                 headers=TOKEN)
    worker.patch(f"/api/runs/{rid}", json={"state": "failed", "ended": "2026-12-10T12:05:00Z", "detail_code": "runner_error",
                                           "progress": {"tasks_completed": 0, "message": "raft setup failed"}}, headers=TOKEN)
    t = worker.post("/api/tasks", json={"kind": "run_failed", "subject": {"type": "run", "id": rid},
                                        "dedupe_key": f"run_failed:{rid}", "assignee_roles": ["subscribers_runs", "admins"]},
                    headers=TOKEN).get_json()
    page = client.get("/queue/").get_data(as_text=True)
    assert f'data-run="{rid}" data-task="{t["task_id"]}">Retry (same workflow run)' in page
    assert "runner_error" in page and "raft setup failed" in page and "qc for P101, attempt 1, failed" in page
    # what the button does: retry, then close the task; the retried run is no longer offered
    r2 = client.post(f"/runs/{rid}/retry", json={})
    assert r2.status_code == 200 and r2.get_json()["attempt"] == 2
    page = client.get("/queue/").get_data(as_text=True)
    assert "Retry (same workflow run)" not in page


def test_a_delivery_being_checked_shows_its_progress(app, worker, client):
    assert worker.post("/api/deliveries", json={"vendor": "VND-A", "folder": "batch-1"}, headers=TOKEN).status_code == 201
    worker.put("/api/deliveries/dlv-000001/files", json=files(*READS[:3], state="landed"), headers=TOKEN)
    worker.put("/api/deliveries/dlv-000001/files", json=files(READS[3], state="verified"), headers=TOKEN)
    login(client, "bob")
    q = client.get("/queue/data.json").get_json()
    [x] = q["arriving"]
    assert (x["delivery_id"], x["listed"], x["checked"], x["checking"]) == ("dlv-000001", 4, 1, 3)
    assert q["count"] == 0                                           # nothing for a person to do
    page = client.get("/queue/").get_data(as_text=True)
    assert "Arriving" in page and "1 of 4" in page and "Nothing is waiting." not in page
