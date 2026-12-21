PRAGMA foreign_keys = ON;

-- One mapping table for every controlled vocabulary (spec section 3).
CREATE TABLE IF NOT EXISTS code_list (
    category    TEXT NOT NULL,          -- cohort, specimen, fraction, material, status, assay, biobank_source, site, unit, sop
    code        TEXT NOT NULL,
    meaning     TEXT NOT NULL,
    active      INTEGER NOT NULL DEFAULT 1,
    sort_order  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (category, code)
);

-- Allowed derivations. Checked when a sample is created; a violation needs a justified, audited override.
--   specimen_fraction   : from=specimen,  to=fraction   (fraction allowed for this specimen)
--   fraction_transition : from=fraction,  to=fraction   (child fraction reachable from parent fraction; same->same always ok)
--   material_transition : from=material,  to=material   (child material reachable from parent material)
--   material_fraction   : from=material,  to=fraction   (if any rows exist for a material, child fraction must be listed)
--   root_material       : from='*',       to=material   (materials a first-generation tube, made straight from a collection, may be)
CREATE TABLE IF NOT EXISTS derivation_rule (
    rule_type   TEXT NOT NULL,
    from_code   TEXT NOT NULL,
    to_code     TEXT NOT NULL,
    note        TEXT,
    PRIMARY KEY (rule_type, from_code, to_code)
);

CREATE TABLE IF NOT EXISTS account (   -- "user" is reserved in PostgreSQL
    username        TEXT PRIMARY KEY,
    display_name    TEXT NOT NULL,
    initials        TEXT NOT NULL,
    password_hash   TEXT NOT NULL,
    role            TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('admin','user','viewer','printer')),   -- printer: print station only
    active          INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    slack_user_id   TEXT                      -- for @-mentions in #igi-notifications (U... or W...)
);

CREATE TABLE IF NOT EXISTS participant (
    participant_id          TEXT PRIMARY KEY,     -- IGI patient ID (P + 3 digits), segment 3 of the sample ID
    cohort_code             TEXT NOT NULL,
    unc_number              TEXT UNIQUE,          -- 3 digits; "UNC" + this is segment 4 of the sample ID
    external_participant_id TEXT,                 -- any other site reference (not printed)
    site_code               TEXT,
    notes                   TEXT,
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    created_by              TEXT,
    deleted_at              TEXT
);

-- A collection is the set of tubes made from one specimen received on one day (the specimen itself is not
-- labelled or stored as a tube). Every tube carries its collection_id; first-generation tubes have no parent.
CREATE TABLE IF NOT EXISTS collection (
    collection_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    participant_id      TEXT NOT NULL REFERENCES participant(participant_id),
    specimen_code       TEXT NOT NULL,
    received_date       TEXT NOT NULL,            -- ISO yyyy-mm-dd; segment 5 of every tube ID from this collection
    site_code           TEXT,
    biobank_source      TEXT,
    received_from       TEXT,                     -- party (clinic, biobank)
    received_by         TEXT,                     -- staff initials
    time_collected      TEXT,                     -- ISO date-time
    time_received       TEXT,                     -- ISO date-time
    container_type      TEXT,
    transport_temp      TEXT,
    appearance          TEXT,
    quantity            REAL,                     -- as received (e.g. 400 mL of fluid)
    unit                TEXT,
    notes               TEXT,
    created_by          TEXT,                     -- username
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    deleted_at          TEXT
);
CREATE INDEX IF NOT EXISTS idx_collection_participant ON collection(participant_id, received_date);

-- Counters the LIMS issues numbers from. Allocation updates the row first, which takes the database's write lock,
-- so concurrent registrations queue up; a rolled-back registration gives its numbers back (no gaps, no duplicates).
CREATE TABLE IF NOT EXISTS id_counter (
    name    TEXT PRIMARY KEY,
    value   INTEGER NOT NULL                     -- last number issued (-1 = none yet)
);

CREATE TABLE IF NOT EXISTS sample (
    sample_id           TEXT PRIMARY KEY,         -- full ID, validated against the pattern in config.py
    serial              INTEGER,                  -- LIMS number (LIMS_NUMBER_DIGITS, default 9 digits), unique, under the 2D code
    -- parsed components (kept in sync with sample_id)
    project_code        TEXT NOT NULL,
    cohort_code         TEXT NOT NULL,
    participant_id      TEXT NOT NULL REFERENCES participant(participant_id),
    unc_id              TEXT NOT NULL,            -- UNC + 3 digits
    received_date       TEXT NOT NULL,            -- ISO yyyy-mm-dd, from the collection
    specimen_code       TEXT NOT NULL,
    fraction_code       TEXT NOT NULL,
    material_code       TEXT NOT NULL,
    aliquot             INTEGER NOT NULL,
    processing_date     TEXT NOT NULL,            -- ISO yyyy-mm-dd, the date part of created_datetime at creation
    -- provenance
    collection_id       INTEGER NOT NULL REFERENCES collection(collection_id),
    parent_id           TEXT REFERENCES sample(sample_id),   -- blank for first-generation tubes
    root_id             TEXT NOT NULL REFERENCES sample(sample_id),   -- the first-generation tube of this line
    -- processing
    created_datetime    TEXT,                     -- when the tube was made
    created_by          TEXT,                     -- operator initials (segment 10)
    sop_code            TEXT,
    biobank_source      TEXT,
    quantity            REAL,
    unit                TEXT,
    freezer             TEXT,
    rack                TEXT,
    box                 TEXT,
    position            TEXT,
    status              TEXT NOT NULL DEFAULT 'Available',
    notes               TEXT,
    -- record bookkeeping
    record_created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    record_created_by   TEXT,
    record_updated_at   TEXT,
    deleted_at          TEXT
);
CREATE INDEX IF NOT EXISTS idx_sample_parent ON sample(parent_id);
CREATE INDEX IF NOT EXISTS idx_sample_root ON sample(root_id);
CREATE INDEX IF NOT EXISTS idx_sample_participant ON sample(participant_id, received_date);
CREATE INDEX IF NOT EXISTS idx_sample_collection ON sample(collection_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_sample_serial ON sample(serial);
CREATE INDEX IF NOT EXISTS idx_sample_status ON sample(status);

-- Append-only: one row per hand-off.
CREATE TABLE IF NOT EXISTS sample_correction (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    sample_id        TEXT REFERENCES sample(sample_id),            -- set for tube-level fields
    collection_id    INTEGER REFERENCES collection(collection_id),  -- set for collection-level fields (received date)
    field            TEXT NOT NULL,                                 -- a field from config.LABEL_FIELDS
    original_value   TEXT,                                          -- value in effect before this correction
    corrected_value  TEXT NOT NULL,
    reason           TEXT NOT NULL,
    recorded_by      TEXT NOT NULL,
    recorded_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_correction_sample ON sample_correction(sample_id);
CREATE INDEX IF NOT EXISTS idx_correction_collection ON sample_correction(collection_id);

CREATE TABLE IF NOT EXISTS custody_event (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    sample_id            TEXT NOT NULL REFERENCES sample(sample_id),
    event_datetime       TEXT NOT NULL,
    from_party           TEXT NOT NULL,            -- person or location
    to_party             TEXT NOT NULL,
    purpose              TEXT,
    condition_on_receipt TEXT,
    initials             TEXT,
    notes                TEXT,
    recorded_by          TEXT NOT NULL,
    recorded_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_custody_sample ON custody_event(sample_id);

CREATE TABLE IF NOT EXISTS data_file (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    sample_id        TEXT NOT NULL REFERENCES sample(sample_id),
    uri              TEXT NOT NULL,                -- gs://bucket/path
    assay_code       TEXT,
    platform_code    TEXT,
    run_id           TEXT,
    checksum_md5     TEXT,
    pipeline         TEXT,
    pipeline_version TEXT,
    notes            TEXT,
    registry_id      TEXT,                         -- dataset ID in the data-librarian registry (Slack bot), if any
    registry_instance TEXT,                        -- which librarian instance, e.g. igi
    library_id       INTEGER,                      -- the confirmed library (automation) this file belongs to
    recorded_by      TEXT NOT NULL,
    recorded_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    deleted_at       TEXT
);
CREATE INDEX IF NOT EXISTS idx_file_sample ON data_file(sample_id);
CREATE INDEX IF NOT EXISTS idx_file_registry ON data_file(sample_id, registry_id);

-- Sequencing QC results, written by the QC workflow (via the data librarian) through POST /api/samples/<key>/qc.
-- One row per (workflow run, tube, file); a row without a file is a whole-dataset result (e.g. MultiQC general
-- stats for a library). Re-posting the same run/tube/file replaces the values. Common metrics are columns;
-- anything else the workflow reports goes in metrics_json, so new tools need no schema change.
CREATE TABLE IF NOT EXISTS seq_qc (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    sample_id          TEXT NOT NULL REFERENCES sample(sample_id),
    data_file_id       INTEGER REFERENCES data_file(id),
    registry_id        TEXT,                         -- data-librarian dataset, if any
    workflow_id        TEXT NOT NULL,                -- e.g. igi_qc
    workflow_version   TEXT,
    workflow_run_id    TEXT NOT NULL,                -- the librarian's run ID
    library_name       TEXT,                         -- the library within the run (quick-qc: manifest Run_Name)
    scheduler_job_id   TEXT,
    qc_status          TEXT NOT NULL CHECK (qc_status IN ('pass','warn','fail','not_assessed')),
    status_reason      TEXT,                         -- which threshold failed, as the workflow states it
    total_reads        BIGINT,
    total_bases        BIGINT,
    mean_read_length   REAL,
    read_n50           REAL,                         -- long reads
    mean_quality       REAL,                         -- mean Phred
    pct_q30            REAL,
    pct_gc             REAL,
    pct_duplication    REAL,
    pct_adapter        REAL,
    pct_mapped         REAL,
    mean_coverage      REAL,
    pct_target_20x     REAL,                         -- WES: target bases at >= 20x
    median_insert_size REAL,
    md5_observed       TEXT,                         -- md5 the workflow computed for the file
    report_uri         TEXT,                         -- MultiQC / NanoPlot HTML etc.
    metrics_json       TEXT,                         -- every other metric, as JSON
    recorded_by        TEXT NOT NULL,
    recorded_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_qc_sample ON seq_qc(sample_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_qc_key2 ON seq_qc(workflow_run_id, sample_id, COALESCE(data_file_id, 0), COALESCE(library_name, ''));
-- One verdict per named check (quick-qc: inputs.integrity, identity.patient, reads.coverage, ...) for a QC result.
CREATE TABLE IF NOT EXISTS seq_qc_check (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    qc_id       INTEGER NOT NULL REFERENCES seq_qc(id),
    check_name  TEXT NOT NULL,
    status      TEXT NOT NULL CHECK (status IN ('pass','warn','fail','not_assessed')),
    observed    TEXT,
    expected    TEXT,
    reason      TEXT
);
CREATE INDEX IF NOT EXISTS idx_qc_check ON seq_qc_check(qc_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_file_uri ON data_file(uri) WHERE deleted_at IS NULL;

CREATE TABLE IF NOT EXISTS audit_log (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ts            TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    username      TEXT NOT NULL,
    table_name    TEXT NOT NULL,
    record_id     TEXT NOT NULL,
    action        TEXT NOT NULL,                   -- insert, update, delete, restore, login
    before_json   TEXT,
    after_json    TEXT,
    reason        TEXT                            -- operator's justification (edit, delete, rule override)
);
CREATE INDEX IF NOT EXISTS idx_audit_record ON audit_log(table_name, record_id);

-- ---------------------------------------------------------------- metadata (added 2026-10-13)

-- Which extra fields apply to a tube, by fraction code, material code, or all tubes ('all','*').
-- A key may be defined under several codes (e.g. cell_count for TUM and CPU); the form merges by key.
CREATE TABLE IF NOT EXISTS attribute_definition (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    scope       TEXT NOT NULL CHECK (scope IN ('fraction','material','all')),
    code        TEXT NOT NULL,                     -- fraction/material code, or '*' for scope 'all'
    key         TEXT NOT NULL,                     -- snake_case identifier, stable across scopes
    label       TEXT NOT NULL,
    type        TEXT NOT NULL CHECK (type IN ('text','number','bool','choice','list','date','datetime')),
    unit        TEXT,
    choices     TEXT,                              -- '|'-separated for type 'choice'
    required    INTEGER NOT NULL DEFAULT 0,
    sort_order  INTEGER NOT NULL DEFAULT 0,
    active      INTEGER NOT NULL DEFAULT 1,
    UNIQUE (scope, code, key)
);

-- Files kept with a tube (traces, images, reports) or shared QC exports (sample_id NULL, used by several tubes).
CREATE TABLE IF NOT EXISTS attachment (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    sample_id     TEXT REFERENCES sample(sample_id),
    filename      TEXT NOT NULL,
    stored_path   TEXT NOT NULL,                   -- relative to ATTACHMENT_DIR
    content_type  TEXT,
    size_bytes    INTEGER NOT NULL,
    md5           TEXT NOT NULL,
    kind          TEXT NOT NULL DEFAULT 'other',   -- qc_export, trace, image, report, other
    instrument    TEXT,                            -- qubit4, nanodrop_one, tapestation, countess3, ...
    notes         TEXT,
    uploaded_by   TEXT NOT NULL,
    uploaded_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    deleted_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_attachment_sample ON attachment(sample_id);

-- One value per (tube, key). Values written by a QC import point at the file they came from.
CREATE TABLE IF NOT EXISTS sample_attribute (
    sample_id             TEXT NOT NULL REFERENCES sample(sample_id),
    key                   TEXT NOT NULL,
    value                 TEXT,
    source_attachment_id  INTEGER REFERENCES attachment(id),
    updated_by            TEXT,
    updated_at            TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    PRIMARY KEY (sample_id, key)
);

-- Label printing: users queue jobs from any browser; the print station (role 'printer', next to the Brady
-- printer) claims them in order and prints them.
CREATE TABLE IF NOT EXISTS print_job (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    requested_by        TEXT NOT NULL,                -- username
    requested_initials  TEXT,
    requested_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    sample_ids          TEXT NOT NULL,                -- JSON list, in print order
    n_labels            INTEGER NOT NULL,
    header              INTEGER NOT NULL DEFAULT 1,   -- print a job header label first
    status              TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','printing','printed','failed','cancelled')),
    station             TEXT,                         -- username of the station that claimed it
    claim_token         TEXT,
    claimed_at          TEXT,
    finished_at         TEXT,
    error               TEXT,
    reprint_reason      TEXT                          -- required when any tube in the job already has a printed label
);
CREATE INDEX IF NOT EXISTS idx_print_job_status ON print_job(status, id);

-- One row per label the station confirmed as printed. A tube's label is printed once; reprints need a reason.
CREATE TABLE IF NOT EXISTS label_print (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    sample_id       TEXT NOT NULL REFERENCES sample(sample_id),
    job_id          INTEGER REFERENCES print_job(id),
    printed_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    station         TEXT,
    reprint_reason  TEXT
);
CREATE INDEX IF NOT EXISTS idx_label_print_sample ON label_print(sample_id);

-- Reagent / kit barcodes: which code-list entry a scanned product is, learned the first time someone scans it.
-- product_key = the GS1 GTIN (14 digits) when the code is GS1, otherwise the raw scanned text.
CREATE TABLE IF NOT EXISTS reagent_barcode (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    product_key  TEXT NOT NULL,
    field_key    TEXT NOT NULL,                  -- metadata field it fills, e.g. kit, extraction_kit, ip_antibody
    code         TEXT NOT NULL,                  -- entry in that field's code list
    created_by   TEXT NOT NULL,
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_reagent_key ON reagent_barcode(product_key, field_key);

-- ---------------------------------------------------------------- automation (igi-automaton, build spec "Data model and states")
-- Written by the worker through the token API (lims/views/automation_api.py) and by people through the session-only
-- actions (lims/views/automation.py). Every state change is also an audit_log row. Opaque ids are formatted from the
-- integer keys: dlv-000042 delivery, wrk-000184 workflow run, tsk-000017 task, byp-000007 bypass, png-000031 ping,
-- lib-000014 library (its sequencing data is named by its output ID, SQ00014).

CREATE TABLE IF NOT EXISTS vendor (
    code             TEXT PRIMARY KEY,               -- e.g. VND-A; the worker maps incoming folders to codes
    name             TEXT NOT NULL,
    incoming_folder  TEXT,
    active           INTEGER NOT NULL DEFAULT 1,
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

-- One row per top-level folder a vendor uploads.
CREATE TABLE IF NOT EXISTS delivery (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    vendor_code      TEXT NOT NULL REFERENCES vendor(code),
    folder           TEXT NOT NULL,
    state            TEXT NOT NULL DEFAULT 'receiving'
                     CHECK (state IN ('receiving','incomplete','awaiting_association','associated')),
    unverified       INTEGER NOT NULL DEFAULT 0,      -- closed by a person without full verification
    first_seen       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    last_upload_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    completed_at     TEXT,                            -- every listed file promoted (awaiting_association)
    closed_by        TEXT,                            -- who closed it unverified
    confirmed_by     TEXT,
    confirmed_at     TEXT,
    UNIQUE (vendor_code, folder)
);

-- One row per uploaded object, reads or not, keyed by its path under the vendor folder.
CREATE TABLE IF NOT EXISTS delivery_file (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    delivery_id      INTEGER NOT NULL REFERENCES delivery(id),
    incoming_path    TEXT NOT NULL,                   -- relative to the vendor folder; starts with the delivery folder
    generation       TEXT NOT NULL,                   -- Cloud Storage object generation (decimal string)
    size             BIGINT NOT NULL,
    computed_md5     TEXT,
    vendor_md5       TEXT,
    state            TEXT NOT NULL CHECK (state IN ('landed','verified','mismatch','unlisted','promoted')),
    data_uri         TEXT,                            -- set when copied into the data bucket (promoted), after confirmation
    is_reads         INTEGER NOT NULL DEFAULT 1,
    manifest_path    TEXT,
    library_id       INTEGER,                         -- proposed or confirmed library (set by the LIMS, not the worker)
    ignored          INTEGER NOT NULL DEFAULT 0,      -- a person marked it as not belonging to any library
    canonical_name   TEXT,                            -- nomenclature v2.3 name, set on confirmation (decision W1)
    data_name        TEXT,                            -- its name under deliveries/<delivery>/ in the data bucket, set on
                                                      -- confirmation; the worker copies it there (null: stays put)
    discarded_at     TEXT,                            -- a person discarded these left-out reads; the worker deletes them
    discarded_by     TEXT,                            -- from the incoming bucket once discard_after has passed (a
    discard_reason   TEXT,                            -- grace period during which Keep or a reopening undoes it)
    discard_after    TEXT,
    updated_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    UNIQUE (delivery_id, incoming_path)
);
CREATE INDEX IF NOT EXISTS idx_delivery_file_library ON delivery_file(library_id);

-- A sequenced library (decisions W3, W5). Every library is a LIB record (sample_id): a tube made in-house, or a
-- record of one the facility made, derived from the tube handed over. Created when a person records a sequencing
-- submission (state submitted, output ID issued then), or proposed by the worker for data with no submission.
CREATE TABLE IF NOT EXISTS library (
    id                       INTEGER PRIMARY KEY AUTOINCREMENT,
    delivery_id              INTEGER REFERENCES delivery(id),      -- the delivery its data came in; null while submitted
    sample_id                TEXT REFERENCES sample(sample_id),    -- the LIB record; for a new proposal, the tube found
    library_type             TEXT,                                 -- code_list category library_type
    output_id                TEXT,                                 -- SQ00012 (nomenclature v2.3), issued by the LIMS
    evidence                 TEXT NOT NULL DEFAULT 'none',         -- how the worker matched the files
    state                    TEXT NOT NULL DEFAULT 'proposed'
                             CHECK (state IN ('submitted','proposed','confirmed','qc_running','eligible','blocked','withdrawn')),
    state_changed_at         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    made_by                  TEXT CHECK (made_by IN ('igi','facility')),
    facility                 TEXT,                                 -- who sequences it, e.g. HTSF
    submission_code          TEXT,                                 -- e.g. HTSF-26-0501
    facility_library_name    TEXT,                                 -- the facility's own name for a library it made
    submitted_by             TEXT,
    submitted_at             TEXT,
    confirmed_by             TEXT,
    confirmed_at             TEXT,
    association_disagreement INTEGER NOT NULL DEFAULT 0,           -- material or tumor/normal disagreed; reason in bypass
    withdrawn_reason         TEXT
);
CREATE INDEX IF NOT EXISTS idx_library_sample ON library(sample_id);
CREATE INDEX IF NOT EXISTS idx_library_delivery ON library(delivery_id);
CREATE INDEX IF NOT EXISTS idx_library_state ON library(state);
-- An output ID is never reused (nomenclature v2.3), withdrawn libraries included; proposals only carry a candidate.
CREATE UNIQUE INDEX IF NOT EXISTS idx_library_output ON library(output_id) WHERE output_id IS NOT NULL AND state <> 'proposed';

-- When each participant's set of eligible libraries last changed (launch condition 3: quiet minutes).
CREATE TABLE IF NOT EXISTS participant_automation (
    participant_id           TEXT PRIMARY KEY REFERENCES participant(participant_id),
    eligible_set_changed_at  TEXT
);

-- One row per launch. Inputs never change; a retry is a new row with the same key and the next attempt.
CREATE TABLE IF NOT EXISTS workflow_run (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    workflow          TEXT NOT NULL,
    version           TEXT NOT NULL,
    runner            TEXT NOT NULL,
    participant_id    TEXT NOT NULL REFERENCES participant(participant_id),
    attempt           INTEGER NOT NULL DEFAULT 1,
    idempotency_key   TEXT NOT NULL,
    trigger           TEXT NOT NULL CHECK (trigger IN ('auto','manual','retry')),
    state             TEXT NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','running','succeeded','failed','cancelled')),
    batch_job_id      TEXT,
    workflows_uri     TEXT,
    results_uri       TEXT,
    supersedes        INTEGER REFERENCES workflow_run(id),
    params_json       TEXT NOT NULL DEFAULT '{}',
    bypass_ids_json   TEXT NOT NULL DEFAULT '[]',
    cancel_requested  INTEGER NOT NULL DEFAULT 0,
    fresh             INTEGER NOT NULL DEFAULT 0,      -- a retry started from scratch (its own engine project)
    flagged           INTEGER NOT NULL DEFAULT 0,      -- an input library was later withdrawn or blocked
    detail_code       TEXT,
    created_by        TEXT NOT NULL,
    created_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    started           TEXT,
    ended             TEXT,
    -- the runner's last reported progress (run_status detail), for the LIMS pages only; never audited or sent to Slack
    progress_completed INTEGER,
    progress_total     INTEGER,
    progress_cached    INTEGER,
    progress_message   TEXT,
    progress_phase     TEXT,                           -- engine | summarizing
    progress_updated   TEXT,
    UNIQUE (idempotency_key, attempt)
);
CREATE INDEX IF NOT EXISTS idx_run_participant ON workflow_run(participant_id, workflow);
CREATE INDEX IF NOT EXISTS idx_run_state ON workflow_run(state);

CREATE TABLE IF NOT EXISTS workflow_run_input (
    run_id      INTEGER NOT NULL REFERENCES workflow_run(id),
    library_id  INTEGER NOT NULL REFERENCES library(id),
    PRIMARY KEY (run_id, library_id)
);
CREATE INDEX IF NOT EXISTS idx_run_input_library ON workflow_run_input(library_id);

-- Something a person must do. At most one open task per dedupe key.
CREATE TABLE IF NOT EXISTS task (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    kind                TEXT NOT NULL,
    subject_type        TEXT NOT NULL,
    subject_id          TEXT NOT NULL,
    subject_workflow    TEXT,
    dedupe_key          TEXT NOT NULL,
    state               TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open','closed')),
    assignee_roles      TEXT NOT NULL,              -- JSON list: admins, confirmers, subscribers_deliveries, subscribers_runs
    created             TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    created_by          TEXT NOT NULL,
    closed              TEXT,
    closed_by           TEXT,
    reminders_sent      INTEGER NOT NULL DEFAULT 0,
    last_reminded_at    TEXT,
    owner               TEXT,                       -- the person it was assigned to (a username), or none
    snoozed_until       TEXT                        -- hidden from the Queue and not reminded until then
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_task_open_key ON task(dedupe_key) WHERE state = 'open';
CREATE INDEX IF NOT EXISTS idx_task_state ON task(state);

-- What people found or did about a task. LIMS only: never sent to Slack.
CREATE TABLE IF NOT EXISTS task_note (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id     INTEGER NOT NULL REFERENCES task(id),
    username    TEXT NOT NULL,
    body        TEXT NOT NULL,
    created     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_task_note_task ON task_note(task_id);

-- One row each time a person bypasses a gate. Never edited or deleted.
CREATE TABLE IF NOT EXISTS bypass (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    gate              TEXT NOT NULL CHECK (gate IN ('delivery_verification','association_check','qc_status','same_person','launch_conditions')),
    subject_type      TEXT NOT NULL,
    subject_id        TEXT NOT NULL,
    subject_workflow  TEXT,
    username          TEXT NOT NULL,
    reason            TEXT NOT NULL,
    bypass_time       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_bypass_subject ON bypass(subject_type, subject_id);

-- Slack notices, claimed by dedupe key before the worker posts them (the worker keeps no state).
CREATE TABLE IF NOT EXISTS notification (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    template      TEXT NOT NULL,
    dedupe_key    TEXT NOT NULL UNIQUE,
    fields_json   TEXT NOT NULL,
    state         TEXT NOT NULL DEFAULT 'claimed' CHECK (state IN ('claimed','sent','failed')),
    mentions_json TEXT NOT NULL DEFAULT '[]',
    thread_key    TEXT NOT NULL,
    slack_ts      TEXT,
    link          TEXT NOT NULL,
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    updated_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_notification_thread ON notification(thread_key, state);

-- Who is mentioned for subscribers_deliveries / subscribers_runs.
CREATE TABLE IF NOT EXISTS notification_subscription (
    username  TEXT NOT NULL REFERENCES account(username),
    topic     TEXT NOT NULL CHECK (topic IN ('deliveries','runs')),
    PRIMARY KEY (username, topic)
);

-- Admin switches: one row (id = 1).
CREATE TABLE IF NOT EXISTS automation_state (
    id                   INTEGER PRIMARY KEY CHECK (id = 1),
    paused               INTEGER NOT NULL DEFAULT 0,
    max_concurrent_runs  INTEGER,                    -- null keeps the configured limit
    updated_at           TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    updated_by           TEXT
);

-- An analysis group: a participant's libraries analysed together (LENS's Group: T0, T1, ... for timepoints or
-- conditions). By default one per collection holding tumor libraries, with every normal (lims/groups.py).
CREATE TABLE IF NOT EXISTS analysis_group (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    participant_id  TEXT NOT NULL REFERENCES participant(participant_id),
    name            TEXT NOT NULL,                    -- the manifest's Group
    collection_id   INTEGER REFERENCES collection(collection_id),  -- the collection a default group follows
    managed         INTEGER NOT NULL DEFAULT 1,       -- 1: the LIMS keeps its members; 0: a person chose them
    created_by      TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    deleted_at      TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_group_name ON analysis_group(participant_id, name) WHERE deleted_at IS NULL;

CREATE TABLE IF NOT EXISTS analysis_group_member (
    group_id    INTEGER NOT NULL REFERENCES analysis_group(id),
    library_id  INTEGER NOT NULL REFERENCES library(id),   -- the library's first data; its top-ups go with it
    PRIMARY KEY (group_id, library_id)
);

-- A succeeded run's summary (build spec, Results): what the worker's summarizer for the run's workflow read from
-- its result files, in the contract's RunSummary shape. Derived data, replaced when the summarizer's version
-- changes; the LIMS draws it and never parses workflow files itself.
CREATE TABLE IF NOT EXISTS run_summary (
    run_id        INTEGER PRIMARY KEY REFERENCES workflow_run(id),
    summarizer    TEXT NOT NULL,                    -- e.g. immunonx/1
    status        TEXT NOT NULL CHECK (status IN ('ok','partial','failed')),
    summary_json  TEXT NOT NULL,
    updated       TEXT NOT NULL
);
