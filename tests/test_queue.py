"""Queue (WP3): what waits on a person, with actions for writers only; and the QC menu's Sample QC tab."""
import io
import os

from conftest import login, make_root, derive, sid
from test_automation_api import READS, TOKEN, confirm, ready_delivery, tubes, worker  # noqa: F401  (fixtures)
from test_qc import FX, TUM


def test_queue_shows_a_delivery_to_confirm(app, worker, client, tubes):
    ready_delivery(worker, tubes)
    login(client, "bob")
    page = client.get("/queue/").get_data(as_text=True)
    assert 'data-delivery="d-0001"' in page and "Confirm delivery d-0001" in page
    for name in READS:
        assert name in page
    assert "1 other file" in page                                    # report.pdf needs nothing
    assert page.count('class="qd-group"') == 2 + 1                    # two proposals and the add-library template
    assert "SQ00012" in page and "(new: no submission recorded)" in page
    assert 'Queue <span class="badge">1</span>' in page
    assert "queue.js" in page

    q = client.get("/queue/data.json").get_json()
    [d] = q["deliveries"]
    assert [g["output_id"] for g in d["groups"]] == ["SQ00012", None]
    assert {f["name"] for f in d["files"]} == set(READS) and d["other_files"] == 1
    assert q["count"] == 1 and "ad-wes-tumor" in q["library_types"]

    # the page's confirm posts this; afterwards the queue is empty
    ids = [g["library_id"] for g in d["groups"]]
    assert confirm(client, tubes, ids).status_code == 200
    assert client.get("/queue/data.json").get_json()["count"] == 0
    assert "Nothing is waiting." in client.get("/queue/").get_data(as_text=True)


def test_viewers_see_the_queue_without_actions(app, worker, client, tubes):
    ready_delivery(worker, tubes)
    login(client, "vic")
    page = client.get("/queue/").get_data(as_text=True)
    assert 'data-delivery="d-0001"' in page and "can see the queue but not act on it" in page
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
