# Instructions for Claude Code

This repo (`qco-boomi-cicd`) is the backend of a Boomi CI/CD pilot: GitHub
Actions packages, tests, and promotes a Boomi integration process
**Dev → PD** (no QA stage). The UI lives in a separate repo,
`qco-boomi-ui` (a Databricks App), which only dispatches this repo's
workflows and reads their results through the GitHub API — mirroring
Quanta's `qco-incorta-cicd` / `qco-incorta-ui` split. Runs can also be
started from the Actions tab; each run opens (then closes) a GitHub Issue as
its audit record. Keep Boomi logic and approval gates here, never in the UI.
The `workflow_dispatch` inputs are the API contract with the UI: every
user-facing workflow takes an optional `requested_by` (the UI's signed-in
user; falls back to `github.actor`), which is what the ledger records.
Seeded from `Rajesh10222002/Boomi_CICD` (main @ f595d9d) with fresh history
and an empty ledger.

Read `README.md` first for the layout and one-time setup the human owner is
handling separately (Boomi API token, repo secrets, GitHub Environments —
**don't ask for these as plaintext, don't put them in any file you commit**;
they arrive as GitHub Actions secrets, added directly in that UI).

## Context you don't have yet — ask before assuming

The human owner is still confirming these. If a task below needs one and it
isn't filled in yet, ask rather than inventing a value:
- Which Boomi process is the actual pilot for the **components.json-driven**
  `ci.yml` run (leave both `process_name`/`component_id` blank to use it —
  currently a placeholder id in `components/components.json`, so that path
  fails by design until this is filled in). Not needed for the normal
  per-process `workflow_dispatch` run — `process_name` alone resolves
  componentId/packageId live via `BoomiClient.find_component_by_name()` /
  `find_latest_package()`.
- The atom IDs for Dev, QA, PD (still placeholders in `environments/*.json`
  — the trial account's environments all show 0 runtimes, so there's no
  atom to attach yet). Environment IDs themselves are filled in.
- Whether PD promotion needs a required-reviewer approval in GitHub — now
  moot for the *mechanism* (every workflow references a `dev`/`qa`/
  `production` GitHub Environment, so any of them can gate on reviewers),
  but which environments actually have reviewers configured, and who, is
  still a human Settings step (the owner is starting by adding themselves
  as the reviewer everywhere, to test the gate end to end).

## What's already here (working)

- `scripts/boomi_client.py` — wrapper over the Boomi Platform API (Basic
  Auth via `BOOMI_TOKEN.<user>` + token; packaging, deployment, execution-
  record polling, live component listing/lookup-by-name, package
  listing/latest-package lookup). Retries 429 (honoring `Retry-After`) and
  transient 5xx, raises `BoomiApiError` with the parsed response body
  otherwise. Base URL defaults to the US platform (`api.boomi.com`) —
  confirm the trial account is actually on that region before relying on it
  (`BOOMI_BASE_URL` overrides it). Credentials default to env vars but can
  be passed as kwargs.
- `scripts/package_component.py`, `scripts/deploy_component.py`,
  `scripts/run_tests.py` — CLI entry points the workflows call.
- `scripts/list_processes.py` — lists live Boomi components by type; for
  `process` (the default) also shows each one's latest packageId. Purely
  informational now — ci.yml/cd.yml resolve these themselves — but useful
  for a quick look, or when a name is ambiguous and an explicit
  componentId is needed.
- `scripts/write_ad_hoc_config.py` — writes a one-process components.json-
  shaped config for an ad-hoc `ci.yml` run; resolves `component_id` from
  `process_name` via `find_component_by_name()` if not given explicitly.
  Prints `resolved-component-id=<id>` on stdout (diagnostics go to stderr)
  so a workflow step can capture it straight into `$GITHUB_OUTPUT`.
- `scripts/update_deployment_ledger.py` — appends to `deployments/ledger.csv`
  and upserts `deployments/current.csv` after a successful deploy. Both now
  have a `version` column (the label `ci.yml`'s `version` input assigned at
  build time). `--component-id`/`--version` are optional: if omitted, looks
  up the most recent ledger row for the same `--package-id` and inherits
  its values. Pure file I/O (no Boomi/GitHub calls) — the calling workflow
  step does the `git commit`/`push`. See `deployments/README.md`.
- `scripts/resolve_current_package.py` — for `cd.yml`: resolves
  `process_name` + `--environment` to the packageId/componentId/version
  `deployments/current.csv` says is live there right now. No fallback to Boomi's "latest ever packaged" lookup (the old
  `resolve_latest_package.py`, since removed) — if there's no ledger row, it falls back to Boomi's *actual* active
  deployment in that environment (`live_deployment.py` /
  `BoomiClient.find_deployed_package()`), so a process deployed by hand in
  the Boomi UI can still be promoted; it hard-fails only if neither has it. That's the enforcement mechanism for "a process can only
  be promoted from an environment it's actually been deployed to."
- `scripts/validate_checklist.py` also follows process-call shapes (`processcall/@processId`, recursive to any depth, cycle-guarded) and runs the same 12-item checklist on each linked process in its own report section. Deliberately does NOT check whether a sub-process is deployed in QA/PD (removed on request). The `processId` attribute is confirmed against a real parent + sub-process.
- `.github/workflows/deployment-history.yml` (read-only: env + process -> every Boomi DeployedPackage record, incl. manual deploys, with CURRENT marked) and `rollback.yml` (env + process + package id from that table -> validates against Boomi's history via `scripts/resolve_rollback_target.py`, tracking issue + diff, environment gate, redeploys, verifies with Boomi, ledger row `action=rollback`). Boomi, not deployments/*.csv, is the source of truth for history. Unconfirmed against a real account: whether Boomi's DeployedPackage query keeps *inactive* (previous) records — if it only returns the active one, history shows a single row and `allow_undeployed` is the way to roll back to a built package.
- **Environment extensions from a store** (see `EXTENSIONS.md`; off unless repo variable `EXT_SYNC=true`): `scripts/apply_extensions.py` (modes plan / dry-run / apply), `extension_store.py` (Oracle or file provider, Fernet-encrypted secrets), `seed_extension_values.py`, `extension_probe.py` + `extension-probe.yml`. **Not wired into `cd.yml` right now** (removed on request, along with `extensions-plan.yml` and the UI's "PD values" page) until a self-hosted runner that can reach the store is set up for this repo; the scripts stay. To bring it back, restore `cd.yml`'s `extension-plan-pd` / `apply-extensions-pd` jobs and `extensions_mode` input from git history, plus `extensions-plan.yml`, and change both repos together (the UI must send `extensions_mode` again). Boomi's EnvironmentExtensions JSON shape and the partial-update call are UNVERIFIED against a real account — first runs are dry-run.
- `scripts/describe_current.py` — display-only (never used for a
  control-flow decision, unlike `resolve_current_package.py`): prints a
  one-line human-readable description of whatever `deployments/current.csv`
  says is live for a process+environment right now, or
  "(nothing deployed yet)". Used by `ci.yml`/`cd.yml`'s `prepare` step to
  build the before -> after diff shown in the tracking issue and job
  summary, ahead of the environment-protection approval gate. Also prints
  `current-package-id`, the raw id `diff_component_versions.py` uses as
  its "before" package.
- `scripts/diff_component_versions.py` — a structural diff (elements
  added/removed, attribute "X changed from A to B") between two packages'
  underlying component definitions, via the new
  `BoomiClient.get_component_xml()` — not a raw XML/line diff, which is
  unreadable anyway since Boomi returns the XML minified onto one line.
  Parses both documents with `xml.etree.ElementTree` and walks them in
  parallel, matching child elements by tag + an identifying attribute
  (`name`/`id`/`key`) where one exists, positionally within same-tag
  groups otherwise; falls back to a raw pretty-printed line diff only if
  a document fails to parse as XML at all. Confirmed against a real
  account (run 36540110917's later promotions): PackagedComponent does
  expose `componentVersion`, and Component GET does accept
  `{componentId}~{version}` for a historical revision — kept failing
  soft anyway (`xml-diff-available=false` + a reason to stderr, no
  exception) in case either behaves differently on some other account, so
  `ci.yml`/`cd.yml` wire it in with `continue-on-error: true`.
- `.github/workflows/ci.yml` ("Build & Deploy to Dev") — `workflow_dispatch`
  only (dropped push/pull_request triggers — packaging/deploying to Dev is
  deliberately a manual action now, not something that fires on every
  commit; see "What's still open" #5). **`process_name` and `version`
  (e.g. `v1.1`) are both required** — no more "leave both process_name and
  component_id blank to bulk-package components.json" path; this workflow
  no longer reads `components/components.json` at all. `component_id`
  stays optional, only for disambiguating a non-unique name. `version`
  becomes the Boomi package's `packageVersion` and is recorded in the
  ledger. Split into a `prepare` job (resolves the process, opens a
  tracking Issue with a `dev: <before> -> <after>` diff via
  `describe_current.py`, prints the same to the job summary) and a
  `build-and-deploy` job (`environment: dev` — gated on that Environment's
  required reviewers if any are configured; packages, deploys, posts a
  native GitHub Deployment record, records the ledger, runs tests, closes
  the issue), mirroring `cd.yml`'s split so the reviewer isn't approving
  blind. Has a `concurrency` group keyed on `process_name`.
- `.github/workflows/cd.yml` — `workflow_dispatch` with only
  `process_name` (+ `requested_by`). It resolves the
  current Dev package (ledger, else Boomi's live deployment) and deploys it
  to production behind the `production` Environment gate. The prepare job
  opens a tracking issue with a before/after diff ahead of the gate; the
  deploy updates the GitHub Deployment record and ledger. Rollback/reusable-call,
  package-history, and debug-secrets workflows have been removed.
- `.github/workflows/list-processes.yml` — one-off `workflow_dispatch`
  lookup for live Boomi processes and their latest package, printed to the
  job summary.

- **For qco-boomi-ui** (it never calls Boomi; it reads these artifacts via the GitHub API):
  - `list-processes.yml` uploads the `process-catalog` artifact
    (`process_catalog.json`, from `list_processes.py --json-out`) and runs
    daily, feeding the UI's process picker. Per process it carries every
    version (`packages`, newest 50), the current saved `componentVersion`
    (the UI flags "changed since Dev" when it's newer than Dev's package's
    `componentVersion`), the sub-processes it calls (`children`, from
    `processcall/@processId` in the saved XML: one Component GET per process;
    `--no-children` skips it), what's live in Dev/PD (`live`) and every package Boomi has a
    deployment record for in each environment, active or not (`deployed`: {env: [packageId]}),
    which is how the app knows what "was in PD before" even for deploys done by hand in Boomi.
  - `review.yml` ("Review Process", no gate/issue; its only write is one summary line per review in `deployments/reviews.csv` via `scripts/record_review.py`, committed like the ledger) runs the
    checklist and the comparison (`compare` = `dev-vs-pd`, `latest-vs-dev`,
    or `custom` with `from_package_id`/`to_package_id`, blank "to" = latest
    saved) and uploads the `review` artifact (`review.json`, built from
    `validate_checklist.py --json-out` and `diff_component_versions.py
    --json-out`). The diff JSON has both the structural change list and
    `side_by_side` (a line diff of both documents pretty-printed one element
    per line, for the UI's two-column code view) and `sub_processes`: every process it calls
    (any depth up to 8, at most 40) compared at the version each side used — from
    `BoomiClient.get_package_manifest()` (PackagedComponentManifest, UNVERIFIED), else the
    sub-process's newest version saved before that package was built
    (`list_component_versions()`); "latest saved" uses each one's latest. An unresolvable one is
    `status: unknown` with a reason, never a failed run; `--no-sub-processes` turns it off.
    ci/cd/rollback tracking issues get the same list as text. Nothing to compare (not in
    Dev, name not found/ambiguous) gives `status: "blocked"` + `message`,
    not a failed run. `validate_checklist.py` with an empty `--package-id`
    checks the latest saved version.
  - Release notes: `ci.yml`'s `comment` input goes into the tracking issue,
    the Boomi package notes (one line, 250 chars) and the ledger `comment`;
    promote/rollback ledger rows inherit it from the package's earlier row.
  - Artifact names and JSON shapes are part of the UI contract, like the
    workflow inputs: change both repos together.

## What's still open

1. **Flesh out `scripts/run_tests.py`.** It currently assumes each test case
   in `tests/*.json` triggers the process via a simple HTTP POST to a listener
   URL and polls the Execution Record API for `COMPLETE`. Confirm this
   matches how the actual pilot process is triggered (it may be a different
   listener type) once that process is chosen, and fill in the real
   assertion logic (`_check_expectation()` is a stub). Until then, a test
   case whose `listener_url` is still the placeholder is **skipped** (not a
   failure) so `ci.yml` can still succeed — confirmed against a real run
   (`Boomi Basics Demo`, run 36540110917) where packaging/deploy/ledger all
   succeeded and only the still-templated `tests/sample_test_case.json`
   was skipped.
2. ~~The tracking issue is created inside the gated job~~ — fixed: `cd.yml`
   splits into `prepare` (resolves the package, opens the issue — ungated)
   and `deploy` (the environment-gated job, posts a Deployment record,
   closes the issue). A reviewer sees the linked issue before approving.
3. **Name resolution assumes unique process names.** `find_component_by_name()`
   raises (failing the run) if two live components share a name and type —
   the fix in that case is passing an explicit `component_id` (found via
   `list-processes.yml`), not silently
   guessing which one was meant.
4. **`ci.yml`/`cd.yml` now push commits back to the repo** (the deployment
   ledger update in `deployments/`), using `permissions: contents: write`
   and the run's own `GITHUB_TOKEN` — deliberately not a PAT, so GitHub's
   built-in "don't re-trigger push-triggered workflows for GITHUB_TOKEN
   commits" safeguard applies and `ci.yml` (push-triggered) can't loop on
   itself. Not yet exercised against a real PR from a fork: GitHub forces
   a read-only `GITHUB_TOKEN` for `pull_request` runs from forks regardless
   of the `permissions:` block, so the ledger push would fail there — it's
   handled gracefully (a `::warning::` annotation, not a failed run), just
   confirm that's still the desired behavior once real PRs are in the mix.
5. **`ci.yml` dropped its `push`/`pull_request` triggers** (workflow_dispatch
   only now). Every automatic run was failing anyway — `components.json`'s
   pilot process_id is still the placeholder from context item #1 above —
   and packaging/deploying to Dev on every commit wasn't wanted even once
   that's fixed; it's meant to be a deliberate developer action. If a
   push-triggered path is wanted again later, it needs to be re-added
   on purpose, not assumed.
6. **The "must be deployed one environment down first" gate and the
   `version` input are new and only exercised against real Boomi data for
   the `ci.yml` -> Dev leg so far** (see item #1's note on run 36540110917).
   Still to be confirmed against the real account: `cd.yml` promoting Dev's
   current package to `qa`, then `qa`'s to `prod`.
7. **Every workflow now references a `dev`/`qa`/`production` GitHub
   Environment for its approval gate** (`ci.yml` newly split into
   `prepare`/`build-and-deploy` for this — see its entry above), and every
   `prepare`-style job writes a before -> after diff to the tracking issue
   and job summary before that gate. Not yet exercised end-to-end against
   real required reviewers on all three Environments — the owner is
   starting by adding themselves as reviewer everywhere to test the gate
   (see the required-reviewer bullet under "Context you don't have yet").
   `dev` likely doesn't exist yet as a
   configured Environment (it auto-creates on first reference with no
   protection rules, i.e. ungated, until reviewers are added to it).
8. ~~`diff_component_versions.py`'s two Boomi-API assumptions are
   unconfirmed~~ — confirmed against a real account: `componentVersion`
   on PackagedComponent and `{id}~{version}` on Component GET both work.
   Went through two more rounds against real diff output:
   - The first version produced a raw XML line diff, useless because
     Boomi returns the whole document as one minified line ("one line
     changed to another line") — replaced with the structural
     element/attribute diff described above.
   - That still showed `object[0] -> process[0] -> shapes[0]` noise
     (meaningless indices on wrapper elements there's only ever one of)
     and gave zero context on added/removed elements (e.g. "shape
     'shape8': added" with no attributes) — a real run showed a shape
     removed + a same-typed shape added + a dragpoint's `toShape`
     retargeted, which reads exactly like Boomi internally renumbering
     an unchanged shape rather than a real content change, but there was
     no way to tell without seeing the shapes' own attributes. Fixed:
     indices are now only shown when a tag genuinely has multiple
     siblings, and added/removed elements print their full attribute set
     (`_attrs_str()`) so a same-type/same-position add+remove pair is
     visibly identifiable as a likely renumbering.
   Still not confirmed: whether dumping *all* attributes on add/remove
   turns out too noisy for a shape with many layout-only attributes
   (x/y-style canvas coordinates) once seen on a bigger real process —
   no evidence either way yet, so nothing's filtered out.

## Ground rules

- Never commit secrets or tokens.
- Every script should run locally with env vars for testing
  (`BOOMI_ACCOUNT_ID`, `BOOMI_USERNAME`, `BOOMI_API_TOKEN`) before it's
  wired into a workflow — don't make the GitHub Actions run the only way to
  test a change.
- Keep `dev`/`qa`/`prod` handling symmetric in the scripts — no special-casing
  one environment's code path, only its config values.
- `ci.yml`/`cd.yml`'s tracking-issue steps use plain `curl`/`jq` against
  `secrets.GITHUB_TOKEN` (both preinstalled on `ubuntu-latest`), matching the
  pattern in `qco-incorta-cicd`'s workflows — don't introduce
  `actions/github-script` or an extra Action for this without a reason to.
