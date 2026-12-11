# Running the LIMS on Cloud Run

The container (`Dockerfile`) runs `flask init-db` (idempotent; one instance at a time on
PostgreSQL) and then gunicorn on `$PORT`. Infrastructure, secrets and the database come from
`igi-automaton` (`infra/`); nothing environment-specific is in this repository.

| Variable | Meaning |
| --- | --- |
| `LIMS_DATABASE_URL` | PostgreSQL URL (Cloud SQL private address, `sslmode=require`) |
| `LIMS_SECRET_KEY` | session signing key; the app refuses to start on Cloud Run without one |
| `LIMS_API_WRITE_TOKEN` | the worker's token (`X-Api-Token`); the automation API accepts nothing else |
| `LIMS_PUBLIC_URL` | optional: base of the links in Slack notices (default: the URL the worker called) |
| `LIMS_ATTACHMENT_BUCKET` | Cloud Storage bucket for attachments |
| `LIMS_WORKERS`, `LIMS_THREADS` | gunicorn processes and threads (default 2 and 4) |

On Cloud Run (`K_SERVICE` is set) session cookies are `Secure` and one proxy hop is trusted for
the client address and scheme.

Any arguments replace the server, so one-off administration runs in the same image, e.g. the first
admin account from a one-off Cloud Run job. A job has no terminal, so the password is passed as an
argument and is visible in the job's configuration: use a temporary one and change it at
`/password` straight after signing in.

```
flask --app app create-user <username> --name "<Name>" --initials <XX> --role admin --password <temporary>
```

Demonstration data, attributed to an existing account (non-destructive; refuses to add a
participant that already exists):

```
flask --app app seed-demo --stage submitted     # every extract handed to sequencing, no data files yet;
                                                # P105/P106 libraries recorded as submitted to HTSF
flask --app app demo-submit                     # those submissions, for a database seeded before them
flask --app app seed-demo                       # also data files and sequencing QC
```

`flask demo-reset` instead wipes the database and rebuilds it with the shared demo accounts; do not
use it on an instance whose accounts you want to keep.

## Tests against PostgreSQL

`LIMS_TEST_DATABASE_URL=postgresql://... pytest` runs the whole suite on PostgreSQL. With the
throwaway `pgserver` package, keep the server's process alive for the whole run: it stops the
server when the process that started it exits.
