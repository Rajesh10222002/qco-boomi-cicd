# Deployment ledger

Metadata this repo maintains about itself — not Boomi API state, and not a
replacement for the GitHub Issues/Deployments audit trail, which is still
the record of *individual runs*. These two CSVs are the record of *what's
actually deployed where*, kept in git so it's diffable and reviewable like
any other change.

- **`current.csv`** — one row per (process, environment): whichever
  package is live there right now. This is what `cd.yml` reads to resolve
  "promote whatever's currently in Dev" for the QA promotion, not "the
  most recently built package overall", which could be a version that was
  built but never actually promoted.
- **`ledger.csv`** — append-only full history of every successful deploy
  (one row per `ci.yml` Dev deploy or `cd.yml` promotion).

Both are written by `scripts/update_deployment_ledger.py`, called by
`ci.yml`/`cd.yml` right after a successful deploy. The workflow step then
commits and pushes the changed files using the run's own `GITHUB_TOKEN` —
GitHub does not re-trigger `push`-triggered workflows for commits made
with that token, so this can't create an infinite loop on `ci.yml`.

Don't hand-edit these — a wrong row here doesn't just look wrong, it changes what the next promotion picks.

## reviews.csv

One row per run of `review.yml` (Review & Compare in qco-boomi-ui), appended by
`scripts/record_review.py` and committed by the workflow, so a review's result
outlives its 30-day `review` artifact. Columns: `timestamp, process_name,
component_id, compare, status (ok|blocked), blocked_reason, from_package_id,
from_label, to_package_id, to_label, checklist_passed/failed/review/total,
changes_added/changed/removed, sub_processes_changed, requested_by, run_url`.
Counts are blank when that part didn't run (e.g. a blocked review). Summary
only: the full checklist and diff are in the artifact while it lasts.
