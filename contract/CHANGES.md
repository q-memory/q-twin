# Contract changes

## 1.2.0 → 1.3.0 (2026-12-11, BUG-B01, BUG-B02)

- `Validate.studies.<id>` may carry **`estimate: {fixed_s, per_seed_s}`**: seconds for one corner on this engine = `fixed_s + per_seed_s × seeds` (the corner `all` three times); rough on purpose; absent when the engine has no constants for that study and size. In every answer that holds a `Validate`: `validate`, `save_version` (201 and 200) and `get_version`. Optional; a client of 1.2.0 keeps working.
- `Run.report_md` (no schema change): a report's `## Method` opens with a short plain summary and may hold a `### Step by step` sub-section, from that line to the next `## ` heading, which a client may leave out (BUG-B02); reports written before 1.3.0 have neither.

## 1.1.0 → 1.2.0 (2026-12-11, G-07)

- New answer **413 `too_large`** (response `TooLarge`) on every call that takes a body: `create_project`, `rename_project`, `save_version`, `validate`, `create_job`, `cancel_job`. The engine refuses a request body over 10 MiB before reading it, from its `Content-Length`, or, sent without one, as soon as more than 10 MiB has arrived. No valid request is that large: six pack texts of 256 kB and a form state of 256 kB, each JSON-escaped at the worst, come to about 9.3 MiB.
- `Error.code` lists `too_large`.
- `create_job` (G-09): the engine's own ceilings, settings of the engine with defaults above every plan: more seeds than `QTWIN_MAX_SEEDS` (1000), a `limits.run_max_s` over `QTWIN_MAX_RUN_S` (14400 s), a non-empty `options` or a pack with more modes than `QTWIN_MAX_MODES` (32) is 400 `bad_request` with the field in `details`; a workspace with `QTWIN_MAX_JOBS` (20) jobs queued or running gets 409 `conflict`. Both statuses were already listed on the call.
- `JobCreate.options` has `maxProperties: 0` (G-12): the schema now says what the engine does, an empty object only.
- Nothing else changes; a client of 1.1.0 keeps working.

## 1.1.0-draft → 1.1.0

`contract/openapi.yaml` 1.1.0 is the engine's own contract. It replaces web's draft 1.1.0-draft and says what the engine answers today. This file lists what differs from that draft, call by call. From 1.1.0 on, a new field or call is a MINOR version.

## Waiting for the founder

1.1.0 is a draft until these are answered. Each is written as built and marked "placeholder" in the contract.

| Decision | What the contract says now | Where |
|---|---|---|
| D-B-12 (1) | `gates.yaml` has no `quantity:` key: a study finds what a gate measures from the gate's name and metric | `Registry.keys` description |
| D-B-16 (2) | A gate row's verdict may be `INFO` (a value reported, not scored; never enters the run's verdict). A run's own verdict stays PASS, AT RISK, FAIL or N/A | `GateRow.verdict` |
| D-B-23 (1) | A repeated `idempotency_key` on `POST /v1/jobs` answers `state: queued` with the position the job holds now, or the first answer's once it left the queue | `create_job` |
| D-B-23 (2) | `compare` names at most 15 packs | `JobCreate.compare` |
| D-B-23 (3) | `eta_s` is estimated from progress while running, else null | `Job.eta_s` |
| D-B-23 (4) | An unknown study is 400, not 422 | `create_job` |
| D-B-23 (5) | Checks run: `_examples`, repeated key, 400s, 404, 422 | `create_job` |
| D-B-23 (6) | A key used by a job of a project deleted since answers 409 `conflict` | `create_job` |
| D-B-23 (7) | An S-8 job whose compared pack is gone when it starts ends `failed`, `pack_invalid` | `Job.reason` |
| D-B-21 (5) | A version's idempotency key is unique per tenant: reused on another project it returns the first project's `n` | `save_version` |
| D-B-20 (1) | `studies[].needs` lists each need's first alternative for the default design | `Registry` |
| D-B-19 (8) | `GET /v1/runs?corner=weak` does not return runs of corner `all` | `list_runs` |

## Every call

- Each call has an `operationId`: web's client method name (`health`, `workers`, `registry`, `sources`, `source_version`, `list_projects`, `create_project`, `get_project`, `rename_project`, `get_version`, `save_version`, `validate`, `create_job`, `list_jobs`, `get_job`, `cancel_job`, `list_runs`, `get_run`, `run_file`, `examples`, `example`, `usage`, `archive`, `delete_project`, `delete_tenant`).
- Every status the engine answers is listed on its call, each error with the one `Error` shape, through named responses: `BadRequest` (400), `Unauthorized` (401, on every call), `NotFound` (404), `Conflict` (409), `NotReady` (422), `Unavailable` (503). The generic `Error` response stays for compatibility.
- `tenant` (query, path or body) is the `Tenant` schema: a UUID or `_examples`; anything else is 400.
- Any write under `_examples` is 400 `bad_request` ("The example projects are read-only"), the two deletes included. The draft named no status; web's mock let these succeed.
- A body or parameter of the wrong type is 400 with `details` (`file: request`, `path` the field), never 422. 422 means only `study_not_ready`.
- Every call that reads the engine's database lists 503 `unavailable` ("The database is not answering"), answered while the database does not answer (no connection, a connection lost, the server stopping or starting). The registry and validate read no database and answer as usual. A query that fails on a database that answers stays a 500.

## Calls

- **health**: 503 listed (database down, or no engine tables).
- **workers**: 503 listed. `Worker` requires all four fields (`id`, `state`, `job_id`, `since`); `job_id` makes it an operator-only call. No `heartbeat` or `alive` field: a worker that stopped answering is still listed.
- **registry**: `studies[].available` added and required (false for S-6). `corners` is an enum of `nominal`, `weak`, `best`; `all` is a job's and a run's corner, not listed. `keys[].path` may end in `*` or hold `<variant>`.
- **validate**: 400 listed (not the six texts, a non-string text, over 256 kB, or over 100,000 YAML values). `Files` refuses any other key. An adapter not in the registry is an error on `pdk.yaml`, path `adapter` (200, `ok: false`). `worst_label` is `none` for a pack with no value.
- **list_projects**: 400 listed. Order stated: newest first by `updated`.
- **create_project**: 400 listed for: a `name` that is not a slug (`ProjectName`, pattern `^[a-z0-9][a-z0-9-]{0,63}$`; the draft had no pattern); an unknown `from`; `from: import` (not available in 0.0.1; when built it will answer 422 `pack_invalid` and create nothing, a MINOR); an unknown example (path `from`); `files` with `blank` or an example (path `files`); `_examples`. The summary no longer says an import saves version 1. `idempotency_key` is 1 to 128 characters; a repeated key answers 201 with the project as it is now.
- **get_project**: 400 listed. `Project.versions` and every `ProjectSummary` field are required (the engine always sends them).
- **rename_project**: 400 listed (`_examples`, a name that is not a slug).
- **get_version**: 400 listed (`n` outside 1 to 2³¹−1, bad tenant). `Version.form_state` is required (null when none).
- **save_version**: 400 and 404 listed. `form_state` may be null. The key rule (unique per tenant) is stated.
- **create_job**: 400, 404 and 409 listed beside 422. `compare: [{project, version}]` added (S-8 only and required for it, at most 15; a list with another study, an empty one included, is a 400 with path `compare`; null is the same as none sent). `corner` is the `Corner` enum (`nominal`, `weak`, `best`, `all`); `all` is 400 for S-7 and S-8. `seeds` and `run_max_s` have a maximum of 2³¹−1. `pack_version` and each `compare` item's `version` are whole numbers from 1 to 2³¹−1: outside that a 400 with path `pack_version` or `compare.<i>.version`, as `get_version` answers for `n`; a version the project does not have is 404.
- **list_jobs**: 400 listed (unknown `state`, bad tenant). `changed_since` keeps every queued or running job.
- **get_job**: 400 listed. `Job` gains `compare` (null but for S-8) and `cancel_requested` (boolean: true once a cancel reached the job while it was running, so web can show that a running job is being stopped); neither is required, so web's mock still validates, and the engine always sends both. `run_id` is held from the study's start and the run is readable only once the state is `done`. `position` can go up as well as down.
- **cancel_job**: 400 and 404 listed. A running job stays `running` until its worker stops it; meanwhile its `cancel_requested` is true.
- **list_runs**: 400 listed. Ordered by the index's `created` (when the job finished), not the header's.
- **get_run**: 400 listed (`project` missing, bad tenant). `RunHeader.verdict` is an enum of PASS, AT RISK, FAIL, N/A; `corner` is the `Corner` enum. `compare` has a schema (`Compare`), null for every study but S-8. Two S-8 packs of one name are labelled apart, in `compare.packs` and in the header's `packs` alike (the header's `packs` holds the same labels: a pack's name, or more only when names repeat).
- **run_file**: the `pattern` on `name` is gone (moved to its description): a name outside it answers 404, and a generic validator would have answered 400. The 200 lists the content types the engine sends (`image/svg+xml`, `text/csv`, `application/x-hdf5`, `text/plain`) instead of `application/octet-stream`; Content-Length is sent. 400 listed.
- **examples**: order stated (by name). **example**: 404 listed; runs newest first; `ExampleSummary.version` is the README front matter's version string.
- **sources**, **source_version**: kept as in the draft, with 401 (and 404 for a version). Not served before product version 0.0.2.
- **usage**: 400 listed (a date not YYYY-MM-DD, `to` before `from`, bad tenant). `runs` and `run_s` count jobs by `started`, not `created` (web's mock counts by `created`).
- **archive**: 400 and 404 listed. Streamed with no Content-Length; the zip's layout is stated; runs come from the run index.
- **delete_project**: 400 (`_examples`, bad tenant) and 404 listed. A repeated delete answers 404 (web's mock answers success); web counts 404 as done. Usage events are kept.
- **delete_tenant**: 400 listed (`_examples`, a tenant that is not a workspace id). Safe to repeat (204). Usage events go with the workspace.
