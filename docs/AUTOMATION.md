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
| `library` | sequenced library: `proposed`, `confirmed`, `qc_running`, `eligible`, `blocked`, `withdrawn` |
| `workflow_run`, `workflow_run_input` | launch, with its fixed input libraries |
| `task` | thing a person must do; one open task per dedupe key |
| `bypass` | gate a person bypassed, with the reason; never edited |
| `notification`, `notification_subscription` | Slack notice claimed by the worker; who gets mentioned |
| `automation_state` | the pause switch and the run limit override |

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
| `POST /deliveries/<d-id>/confirm` | user, admin | Confirm every library of a delivery: files, LIMS number, library type. A tube whose material the type does not accept needs a `reason` (an association-check bypass). Issues output IDs, sets each file's v2.3 `canonical_name`, adds `data_file` rows. |
| `POST /deliveries/<d-id>/close` | user, admin | Close a delivery without full verification (`reason`); the worker then promotes what is there. |
| `POST /libraries/<id>/withdraw` | user, admin | Undo an association (`reason`). Flags the runs that used it; the files stay in the bucket. |
| `POST /libraries/<id>/bypass` | user, admin | Admit a blocked library past a failed QC status or same-person check (`gate`, `reason`). |
| `POST /runs/launch` | user, admin | Start a workflow by hand for a participant (`workflow`, `participant`, `reason`, optional `library_ids`). |
| `POST /runs/<r-id>/retry`, `/cancel` | user, admin | Next attempt of a failed run; ask the worker to cancel one. |
| `POST /automation/pause`, `/resume`, `/limits` | admin | Stop or restart automatic launches; override the run limit. |
| `POST /tasks/<t-id>/close` | user, admin | Close a task that has been dealt with. |

Every change writes an audit-log row naming the worker or the person.
