# Automation records and API (igi-automaton)

The cloud worker in [igi-automaton](https://github.com/igi-unc/igi-automaton) records vendor deliveries,
library proposals, workflow runs, tasks and Slack notices here. The contract is igi-automaton's
`contracts/openapi/lims-automation.yaml`; the rules live in `lims/automation.py`.

## Records

| Table | One row per |
| --- | --- |
| `vendor` | vendor credential (created on its first delivery) |
| `delivery` | top-level folder a vendor uploads: `receiving`, `incomplete`, `awaiting_association`, `associated` |
| `delivery_file` | uploaded object: `landed`, `verified`, `mismatch`, `unlisted`, `promoted` |
| `library` | sequenced library, always a LIB record: `submitted`, `proposed`, `confirmed`, `qc_running`, `eligible`, `blocked`, `withdrawn` |
| `workflow_run`, `workflow_run_input` | launch, with its fixed input libraries |
| `task` | thing a person must do; one open task per dedupe key |
| `bypass` | gate a person bypassed, with the reason; never edited |
| `notification`, `notification_subscription` | Slack notice claimed by the worker; who gets mentioned |
| `automation_state` | the pause switch and the run limit override |

Every library is a LIB tube record (materials `LIB` and `CDN` join the material list). A LIB tube
made in-house is the library. When the facility makes it, the LIMS records a LIB derived from the tube
handed over, held there (status Shipped). The library type is checked against what the library was
made from, walking up past LIB and CDN steps (`source_materials` in the contract), and against tumor or
normal from the tube's specimen (`TUMOR_SPECIMENS`, plus `TUMOR_SPECIMENS_BY_COHORT`: AML blood and
marrow are tumor). Output IDs (`SQnnnnn`) are issued once and never reused. QC results are posted on
the library's own LIMS number.

`account.slack_user_id` and `data_file.library_id` are new columns. `library_type` is a code list
loaded at `flask init-db` from `lims/contracts/library_types.yaml`, a copy of igi-automaton's.

## Who can do what

The worker uses `LIMS_API_WRITE_TOKEN` in `X-Api-Token`. The automation endpoints under `/api`
(deliveries, proposals, libraries, runs, tasks, notifications, automation state) accept that token
and nothing else, not even an admin's session. The token can only make worker moves: it cannot
associate a delivery, withdraw a library, bypass a gate, pause automation or start a run by hand.

People do those in a browser session. Until the pages arrive (WP3) these routes take JSON or form
fields and answer in JSON:

| Route | Role | What it does |
| --- | --- | --- |
| `POST /submissions` | user, admin | Record tubes sent for sequencing (`facility`, optional `submission` code, `libraries: [{lims_number, library_type, reason?, facility_library_name?}]`). Creates each LIB record, issues its output ID for the sample sheet, records the hand-off; state `submitted`. A tube that does not suit the type needs a `reason` (an association-check bypass). |
| `POST /deliveries/<dlv-id>/confirm` | user, admin | Confirm every library of a delivery: files plus a submitted `library_id`, or a LIMS number and library type for data that came without a submission (the LIMS then records the LIB and issues the output ID, with the same checks). Sets each file's v2.3 `canonical_name` (`<LIB sample ID>_<tag>_<output ID>...`), adds `data_file` rows. |
| `POST /deliveries/<dlv-id>/close` | user, admin | Close a delivery without full verification (`reason`); the worker then promotes what is there. |
| `POST /libraries/<id>/withdraw` | user, admin | Undo an association (`reason`). Flags the runs that used it; the files stay in the bucket. |
| `POST /libraries/<id>/bypass` | user, admin | Admit a blocked library past a failed QC status or same-person check (`gate`, `reason`). |
| `POST /runs/launch` | user, admin | Start a workflow by hand for a participant (`workflow`, `participant`, `reason`, optional `library_ids`). |
| `POST /runs/<wrk-id>/retry`, `/cancel` | user, admin | Next attempt of a failed run; ask the worker to cancel one. |
| `POST /automation/pause`, `/resume`, `/limits` | admin | Stop or restart automatic launches; override the run limit. |
| `POST /tasks/<tsk-id>/close` | user, admin | Close a task that has been dealt with. |

Every change writes an audit-log row naming the worker or the person. The one exception is run progress:
`PATCH /api/runs/<wrk-id>` may carry `progress: {tasks_completed, tasks_total?, tasks_cached?, message?}`
(the runner's `run_status` detail) while the run is running or with its move to succeeded or failed.
The LIMS keeps the latest one, stamps when it arrived and shows it on the analysis dashboard; a
progress-only update writes no audit row, and the message never reaches Slack.

## Analysis dashboard

**Analysis** (menu, every role) shows where things are: counts of running, queued and waiting
work; libraries by stage (submitted, data in, confirmed, in QC, eligible, blocked); runs in
progress with their inputs, task progress, last message and time running (flagged when no progress
has arrived for 30 minutes); how many things wait on a person (linking to the Queue); each
participant's libraries by stage and latest run per workflow; and runs finished in the last 14 days.
It reloads every minute while the tab is visible. The same data is at `/analysis/data.json` (session
login).

## Queue

**Queue** (menu, with a count of waiting items) lists what waits on a person and holds the
person-only actions, which post to the session routes above:

* **Deliveries to confirm.** One card per delivery whose files all arrived and matched their
  checksums, with one row per read set (R1, R2 and index reads of one library together). Each row's
  **Belongs to** starts at the worker's guess and offers every library the files could be, grouped
  by participant (a delivery can cover several): the delivery's proposals, submitted libraries
  still waiting for data, a new library (tube, type and, if the tube does not suit the type, a
  reason), or ignore. Rows naming the same library are sent as one. Confirm posts
  `{libraries: [{library_id?, lims_number?, library_type?, reason?, files}], ignored}` to
  `/deliveries/<id>/confirm`; a proposal no row names is not sent, which releases it.
* **Blocked libraries**, with the gate that failed. Admit posts the gate and a reason to
  `/libraries/<id>/bypass`; the recorded result is kept.
* **Open tasks.** Close, with an optional note.
* **Waiting on the vendor.** Uploads that stopped early; close one without full verification,
  with a reason, once the vendor says it is finished.

Viewers see the lists without the actions. The data is at `/queue/data.json` (session login).
