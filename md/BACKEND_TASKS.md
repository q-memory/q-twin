# q-twin Backend — Task Board

| | |
|---|---|
| **Owner** | The founder (Q-Memory) |
| **Version** | **0.0.1 · 2026-12-10 · first version.** Written from BACKEND.md 2.6, ARCHITECTURE.md 2.8, API_MAP.md 1.1, FEATURES.md 1.0, the draft contract 1.1.0-draft and an inventory of the internal archive. It replaces the engine rows of the task list of 7 December (§16 maps the old ids) |
| **Scope** | Everything needed to take this repository from empty to an engine the website can switch to: API v1, the worker, the example projects, a published contract and an image |
| **Not in scope** | The website (it has its own board; its phases H and D use what this board delivers). Deployment of the hosted service. Data feeds (F) and the local viewer (L) are listed only as deferred phases |
| **Licence** | FSL-1.1-ALv2, as the public licence page says. This repository is public, so the rules of §0 bind every row |

> **Approved by the founder on 2026-12-10.** Work started with phase R.

> This is the working board. Update **Status** and **Notes** as work moves. A task is **Done** only when its exit test (in Notes or the phase's Definition of Done) is met and `make check` passes.

---

## 0. How to read this board

### Status

| Icon | Status | Meaning |
|---|---|---|
| ⬜ | To Do | Not started; dependencies may still be open |
| 🔄 | In Progress | Someone is working on it |
| 👀 | In Review | Built; waiting for review or founder sign-off |
| ✅ | Done | Accepted |
| ⛔ | Blocked | Waiting on an open decision (§15), a founder action (§14) or another task |
| ✖ | Dropped | Decided not to do; kept on the board as a record |
| 💤 | Deferred | Planned for after launch |

### Other columns

| Column | Values |
|---|---|
| **ID** | `<phase>-<nn>`: `R` repository, `C` clean copy, `T` service (build step 1), `K` packs and projects (step 2), `J` jobs, worker and runs (step 3), `X` examples (step 4), `U` tenants (step 5), `W` with web, `F` data feeds (step 6), `L` local viewer and theme. The letters differ from the website board's, so an id names one task across both boards |
| **Pri** | **P0** needed for launch · **P1** should be in launch · **P2** nice to have |
| **Est** | Story points: 1 (hours) · 2 (half day) · 3 (a day) · 5 (2–3 days) · 8 (a week; split it if you can) |
| **Depends** | Task ids, decisions (`D-…`, §15) or founder actions (`N-…`, §14) that must be done first |
| **Ref** | Section of `BACKEND.md` (`B§`), `ARCHITECTURE.md` (`A§`), `API_MAP.md` (`M§`) or `FEATURES.md` (`FT§`); `was V2-nn` is the id in the old task list |

### Hand-over notes (2026-12-10)

For whoever implements next. Read §0 first, then this.

**Where things stand (after wave 1).** Phase R is done except R-10 (the founder's sign-off). Build step 1 is done. Done in phase C: C-01, C-05, C-06, C-07; in K and J: K-05, J-01, J-06. Next: C-04 (D-B-3 and D-B-7 are closed), then C-02, C-03, C-08. J-03 can start now (J-01 is done, D-B-6 closed). K-06 and K-07 wait for K-04 as well as K-05. D-B-4 and D-B-5 still block C-09 and K-02.

**Every day.**
- `make install` once, `make db` to start the test database, then `make check`. Parallel agents each need their own database in that container (`CREATE DATABASE qtwin_<x>`, then point `QTWIN_TEST_DATABASE_URL` at it), because the migration tests drop schema `engine`. A git worktree does not hold `md/platform/`: read it from the main checkout and set `QTWIN_NODATA_TERMS` to its absolute path. A row is Done only when `make check` passes.
- Write the test first and see it fail. Each task's exit test is in its Notes.
- Work on the branch `dev`; parallel agents branch from `dev` and are merged back into it. `main` moves only when the founder says so (founder, 2026-12-10). **Do not push**: the founder pushes. The repository is public and `dev` is on GitHub, so a commit is public the moment it is pushed. This repository's git e-mail is a placeholder until N-11 is done.
- When a row is done: set its Status, write "Done <date>" and what was built in its Notes, update the phase's line in §1, and add a line to the change log. The version stays 0.0.1 until the founder says otherwise.

**The public repository.**
- No internal name, person, foundry, server address or e-mail address in any tracked file, this board and commit messages included. `make nodata` checks it with the private list in `md/platform/nodata_terms.txt`.
- `md/platform/` holds the design documents. Read them; never edit or commit them.
- In a test, a planted private value is put together at run time, so the test file itself holds none (see `tests/test_no_data.py`).

**The internal archive.** Copy one file at a time, as §3 says, and clean it before the first `git add`. Never copy the company's calibration module, `designs/`, `results/` or the archive's `md/`. Anything the private plug-in will have to do goes into [`Q_TWIN_CALIBRATION.md`](Q_TWIN_CALIBRATION.md) §4.

**Ask the founder first.** D-B-3 and D-B-7 block C-04 and C-10. D-B-4 blocks C-09 and K-02. Do not pick an option yourself.

**How the service is put together.**
- A new call: a module under `engine/api/`, included in the `/v1` router in `engine/app.py`. The token check sits on that router. Remove the call from `NOT_BUILT` in `tests/test_contract.py`, and validate its answers with `contract_tools.check`.
- A call that names a project, a job or a run takes `TenantQuery` or `TenantPath` from `engine/tenancy.py`. A test finds the ones that do not.
- An error is `raise EngineError(status, code, message, details)`. Each item of `details` needs `file`, `path` and `message`.
- A new setting goes into `engine/config.py`, `.env.example` and `tests/test_config.py` together. Code never reads the environment anywhere else.
- A new table: a new file in `migrations/versions/`, in schema `engine`.

**Found the hard way.**
- This FastAPI version keeps an included router as one object, so `app.routes` does not list the `/v1` routes. Walk the calls with `tests/route_tools.py`, which reads `app.openapi()`.
- The test client needs `httpx2`, not `httpx`.
- `ruff` flags `subprocess.run` without `check=`. Run `make lint` before a commit.
- Port 8000 on this machine is the website's; the engine's `make dev` uses 8001 and the test database 5433.

### Public repository

These rules bind every task, and this board too.

1. **Code only.** No real pack, no result, no value under NDA, no secret (A§4 rule 1).
2. **No internal name.** No internal project name, person's name, plan, price, server address or e-mail address in any tracked file. The no-data check (R-05) scans `md/` as well.
3. **The design documents are local copies.** They sit in `md/platform/`, which git ignores. They are mastered in the website repository: a change is made there and copied again, never edited here.
4. **Every private value is a setting** read from the environment (R-04). The repository holds `.env.example` only.
5. **From the internal archive, file by file.** Each file is read, copied and cleaned in a phase C task. Nothing is copied in bulk. §3 says what is never copied.

### One workspace, one tenant (founder, 2026-12-10)

This is a SaaS: each user's workspace is one tenant. No call, job, run, file, comparison, usage figure, archive or delete can read, list, compare, return or change another tenant's data, by any route. A row is not Done until a test shows a request naming another tenant's project, version, job or run answers 404 and reveals nothing. The one shared set is `_examples`, which is read-only; to use an example in a study, a user starts a project from it, and the copy is theirs (X-04).

---

## 1. Phase overview

| Phase | Goal | Build step (B§0) | Tasks | Pts | Status |
|---|---|---|---|---|---|
| **R** · Repository | Licence, layout, packaging, settings, CI, the no-data check, the publication audit | before 1 | 11 | 21 | 🔄 10 of 11 done; R-10 waits for the founder |
| **C** · Clean copy | Physics, pack loader, studies, figure style and readers from the internal archive, cleaned | before 2 and 3 | 12 | 44 | 🔄 4 of 12 done (C-01, C-05, C-06, C-07) |
| **T** · Service | App, token, tenant scope, error shape, request id, database, health, contract tests | 1 | 9 | 20 | ✅ done 2026-12-10 |
| **K** · Packs and projects | Registry, validate, projects and immutable pack versions | 2 | 9 | 28 | 🔄 1 of 9 done (K-05) |
| **J** · Jobs, worker, runs | Queue, worker, limits, run index, run calls and files | 3 | 12 | 46 | 🔄 2 of 12 done (J-01, J-06) |
| **X** · Examples | The example projects under `_examples` and their two calls | 4 | 5 | 12 | ⬜ |
| **U** · Tenants | Usage, archive, the two deletes, workers | 5 | 6 | 17 | ⬜ |
| **W** · With web | Published contract, web's own cases passing, the engine image, security review | serves web's H-01 to H-04 | 6 | 18 | 🔄 1 of 6 done (W-04) |
| **F** · Data feeds | Source schema, sync, the `source` adapter, the two sources calls | 6, after launch | 6 | — | 💤 |
| **L** · Local viewer and theme | Read-only local viewer; shared theme package | later | 2 | — | 💤 |

```mermaid
flowchart LR
  R[R · Repository] --> T[T · Service<br/>step 1]
  R --> C[C · Clean copy]
  T --> K[K · Packs and projects<br/>step 2]
  C --> K
  K --> J[J · Jobs, worker, runs<br/>step 3]
  J --> X[X · Examples<br/>step 4]
  J --> U[U · Tenants<br/>step 5]
  X --> W[W · With web]
  U --> W
  W -.after launch.-> F[F · Data feeds<br/>step 6]
  W -.later.-> L[L · Local viewer and theme]
```

**Order rule:** phase T needs only phase R, so build step 1 can be reached before any physics arrives. Phase K needs phase C, because the registry and `validate` read the studies' own key lists.

---

## 2. Taken from the website repository

Copied on 2026-12-10 from the website repository (`q-twin-cloud`, private) at its commit `e8f6ff1` (task R-01).

| File | Version | Here | In git |
|---|---|---|---|
| `md/BACKEND.md` | 2.6 | `md/platform/BACKEND.md` | no |
| `md/ARCHITECTURE.md` | 2.8 | `md/platform/ARCHITECTURE.md` | no |
| `md/API_MAP.md` | 1.1 | `md/platform/API_MAP.md` | no |
| `md/FEATURES.md` | 1.0 | `md/platform/FEATURES.md` | no |
| `web/engine_fake.py`, `tests/test_engine_contract.py`, `tests/test_engine_fake.py` | — | `md/platform/reference/` | no: website code, kept as a reference for the mock's behaviour and its test cases |
| `contract/openapi.yaml` | 1.1.0-draft | `contract/openapi.yaml` | yes: the start of this repository's own contract |
| `fixtures/engine/examples/` | the two made-up packs, six files each | `fixtures/engine/examples/` | yes. The mock's canned answers were not kept (founder, 2026-12-10): the contract holds the shape of every answer |

Not taken: the website's own design and board, its operator-tools document (it concerns the website; the engine's two operator commands and the token change are rows X-01, X-02, F-02 and W-04), its page-data schema, its code, its settings files and its retired static mock.

---

## 3. Source map: internal archive → this repository

The internal archive is the old project (local folder `q-twin_OLD`, next to this repository). Paths below are in the archive.

| Archive path | What it is | Action | Task |
|---|---|---|---|
| `qmemory_sim/labels.py`, `pdk/base.py`, `detectors.py` | Evidence labels and verdict words; the adapter interface; the detector model | Copy as is | C-01 |
| `qmemory_sim/__init__.py` | Package docstring | Write new | C-01 |
| `qmemory_sim/packs.py` | The pack loader and its load rules (530 lines) | Copy after cleaning: the docstring's example pack name; the method and adapter checks read registries | C-02 |
| `qmemory_sim/calibration/__init__.py`, `local_variance.py` | The method list; a published method | Copy after cleaning: the package docstring; the chip model classes move to a neutral module | C-04 |
| `qmemory_sim/calibration/`, every other module | The company's own method | **Never** | — |
| `qmemory_sim/pdk/__init__.py`, `generic_specs.py` | Adapter choice; the pack-values adapter | Copy after cleaning: no built-in default adapter; docstrings | C-05 |
| `qmemory_sim/pdk/`, the three foundry-kit modules | One working kit adapter, two name-only stubs | Not copied: a kit is a plug-in (B§7.4) | F-05 |
| `qmemory_sim/mesh.py`, `thermal.py`, `classical.py`, `photons.py`, `sources.py` | Mesh maths, heater model, metrics, photon statistics, pair source (700 lines) | Copy after cleaning: docstring references to internal documents; code unchanged | C-06 |
| `qmemory_sim/ai.py`, `qml.py`, `hil.py` | Empty stubs | Left out until something is built in them | — |
| `theme/report_style.py` | The figures' matplotlib style; six studies import it | Copy as is | C-07 |
| `theme/` (the rest), `api/static/fonts/` | Tokens, CSS, fonts under the Open Font License | Later, with the theme package | L-02 |
| `studies/_run.py` | Shared run helpers (223 lines) | Copy after cleaning: help text; new `--pack-dir` and `--results-root` | C-08 |
| `studies/s1_drive.py`, `s8_compare.py`, `s6_ai_bits.py` | The studies that do not calibrate (S-6 is a stub) | Copy after cleaning: default packs, fixed gate ids, report text | C-09 |
| `studies/_chip.py`, `s2` to `s5`, `s7` | The studies that calibrate a chip (2,666 lines) | Copy after cleaning: calibration through the entry point with the ideal fallback; constants and report text that cite internal documents | C-10 |
| `api/readers.py` | Results scan and HDF5 readers (358 lines) | Copy after cleaning, to `engine/readers.py`: one hard-coded path; tenant and project in every path | C-12 |
| `api/main.py`, `api/config.py` | App factory, settings | Pattern only: they have no token, no tenant and no database | T-01, R-04 |
| `api/dashboard.py`, `render.py`, `templates/`, `static/` | The HTML dashboard and report rendering | Later, to `viewer/`, cleaned | L-01 |
| `api/dashboard.yaml` | Dashboard text of the internal programme | **Never** | — |
| `tools/check_excluded_deps.py` | CI check on excluded dependencies | **Never**: no package is excluded by name (D-B-8) | — |
| `tools/`, the two research scripts | Internal research | **Never** | — |
| `tests/test_labels.py`, `test_mesh_cells.py` | Unit tests with almost no data | Copy after cleaning | C-01, C-06 |
| `tests/conftest.py`, `test_packs.py`, `test_readers.py`, `test_s1.py` to `test_s8.py` | Tests built on the internal packs | Rewrite on made-up packs: the cases are kept, the data replaced | C-03, C-09, C-10, C-12 |
| `tests/fixtures/`, `tests/test_mock.py` | Copies of internal packs and reports; checks of the old mock | **Never** | — |
| `designs/`, `results/` | The company's packs and results | **Never** | — |
| `sandbox/`, `TEMP/` | The two static mocks | **Never** | — |
| `md/` | Internal documents; one holds a server address | **Never** | — |
| `README.md`, `PRODUCT.md`, `pyproject.toml`, `requirements.txt`, the CI workflow | Project files that describe the internal programme | Write new; the old ones are a pattern only | R-03, R-06, R-09 |

---

## 4. Phase R — Repository

Goal: anyone can read the repository from its first commit. It has a licence, a layout, settings that hold no private value, and checks that keep data out.

| ID | Task | Ref | Depends | Pri | Est | Status | Notes |
|---|---|---|---|---|---|---|---|
| R-01 | Take the design documents, the draft contract and the two made-up example packs from the website repository | B§0 | — | P0 | 1 | ✅ | Done 2026-12-10. §2 lists what was taken and at which version. Each copy was compared with its source |
| R-02 | Ignore rules for a public repository | A§4 rule 1 | — | P0 | 1 | ✅ | Done 2026-12-10. `.gitignore` block "q-twin": `md/platform/`, `.env.*` except `.env.example`, `sources.yaml`, `data/`, `*.db`, `.impeccable/` |
| R-03 | Packaging and layout: `pyproject.toml`, `Makefile`, the empty packages of B§2 | B§2 | R-02 | P0 | 2 | ✅ | Done 2026-12-10. `pyproject.toml` (the version is read from `engine.__version__`, 0.0.1; Python 3.12 or later; extras `engine`, `sentry`, `dev`) and a `Makefile` with `install`, `test`, `lint`, `imports`, `nodata` and `check`. The targets `dev`, `worker` and `migrate` come with T-01, J-04 and T-05, when there is something to run. Empty packages `engine`, `qmemory_sim` and `studies`. `make install` and `make check` pass |
| R-04 | Settings from the environment: `engine/config.py` and `.env.example` | B§9, A§8.1 | R-03 | P0 | 3 | ✅ | Done 2026-12-10. `engine/config.py`: `load_settings()` reads only the environment, returns a frozen object, and raises one `ConfigError` that lists every problem. The database URL and the token have no default in any mode; in development only the data folder has one (`data`). Production refuses a missing database URL, a data folder that is not set or does not exist, a token that is missing or under 32 characters, and a next token under 32 characters. Secrets are left out of the settings' printed form, and a refused token is not echoed. `.env.example` holds development values only: a test loads it in development and sees it refused in production. 21 tests in `tests/test_config.py` |
| R-05 | The no-data check: `scripts/check_no_data.py`, `make nodata`, a test | A§4 rule 1 | R-03 | P0 | 2 | ✅ | Done 2026-12-10. `scripts/check_no_data.py` and `make nodata`. It finds server addresses, e-mail addresses and database URLs on a host other than `localhost` or the compose service, in every file git tracks or would track, `md/` included; files git ignores are not scanned. The internal names are read from the file named by `QTWIN_NODATA_TERMS` (D-B-2, accepted with the board): locally `md/platform/nodata_terms.txt`, in CI the repository secret `NODATA_TERMS` (N-8). A name that is found is counted and never printed, because CI logs are public. Without the file the check says the name search was skipped. 15 tests in `tests/test_no_data.py`, one of which scans this repository |
| R-06 | CI workflow | A§4 | R-03, R-05 | P0 | 2 | ✅ | Done 2026-12-10: the first run, on the founder's push of `dev`, passed on 3.12 and 3.13. Built 2026-12-10. `.github/workflows/ci.yml`, on push and pull request, Python 3.12 and 3.13: ruff, the import rules, the no-data check with the secret `NODATA_TERMS`, pytest, and a dependency licence report kept as a build artefact (was V2-05). A PostgreSQL service container is ready for the database tests (T-05, J-11). No package is excluded by name (D-B-8). |
| R-07 | Import rules as `import-linter` contracts | A§4 rule 3, B§10 | R-03 | P1 | 2 | ✅ | Done 2026-12-10. Two contracts in `pyproject.toml`, run by `make imports`: `qmemory_sim` and `studies` do not import `engine`; nothing imports `qtwin_calibration`, the private plug-in's package, which is found only through the entry point `qtwin.calibration`. Both were seen to fail on a planted import. `viewer` joins the contracts with L-01. `tests/test_import_rules.py` compares the modules of `qmemory_sim/calibration/` with an allow-list (`__init__`, `model`, `ideal`, `local_variance`) |
| R-08 | Licence and community files | A§4 rule 5, was V2-04 | N-1, N-2 | P0 | 2 | ✅ | Done 2026-12-10. `LICENSE` written from the official FSL-1.1-ALv2 template (fsl.software), unchanged apart from its notice "Copyright 2026 Q-Memory Ltd". `pyproject.toml` declares `license = "FSL-1.1-ALv2"` and `license-files = ["LICENSE"]`. `SECURITY.md` asks for reports through the repository's private vulnerability reporting, with no personal address. `CONTRIBUTING.md`: pull requests are not accepted until a contributor agreement exists; issues are welcome (N-2) |
| R-09 | `README.md` for a public reader | B§1, B§9 | R-04, T-09 | P1 | 2 | ✅ | Done 2026-12-10. `README.md`: an early-state note; what the engine is and is not; running it with compose and without Docker; a marked "Not yet" placeholder for running a study from the command line (fill in with C-08); the settings tables; the make targets; what is not included; the licence, with links to `LICENSE`, `CONTRIBUTING.md` and `SECURITY.md`. `tests/test_readme.py` keeps the settings and make tables in step with the code |
| R-10 | Publication audit before the first push that carries code | A§4, was V2-01, V2-03 | N-3, N-4 | P0 | 2 | ⬜ | Read every tracked file once. Run `make nodata` with the name list. Check that `git log --all --stat` shows no file that should not be there, and that `md/platform/` was never tracked. The founder signs off (N-4). Repeat before publication day |
| R-11 | Logging: structlog JSON lines, optional error reports | A§8.2 | R-04 | P1 | 2 | ✅ | Done 2026-12-10. `engine/log.py`: `configure_logging()` writes one JSON object per line with the level, a UTC timestamp and whatever is bound for the request (T-04 binds the request id). `init_error_reports()` does nothing and imports nothing when `SENTRY_DSN` is empty; with a DSN it starts error reports with `send_default_pii` off, and says clearly when the `sentry` extra is not installed. 5 tests in `tests/test_log.py` |

**Definition of Done (R):** `make check` (lint, import rules, no-data check, tests) passes locally and in CI. The repository holds a `LICENSE`. `.env.example` is the only settings file in git. The audit of R-10 is signed before the first push that carries code.

---

## 5. Phase C — Clean copy

Goal: the physics and the studies arrive from the internal archive as clean code. Nothing internal is left in a name, a default, a comment or a report text, and every test runs on made-up packs.

Rule for every row: read the file in the archive, copy it, clean it, run `make nodata` with the name list. Order: C-01, C-04, C-05, C-02, C-03, then the rest.

| ID | Task | Ref | Depends | Pri | Est | Status | Notes |
|---|---|---|---|---|---|---|---|
| C-01 | The modules that are clean today: `labels.py`, `pdk/base.py`, `detectors.py`, with `tests/test_labels.py` | B§8 | R-03 | P0 | 2 | ✅ | Done 2026-12-10. `labels.py`, `detectors.py`, `pdk/base.py` and `tests/test_labels.py` copied and cleaned of internal references; new `tests/test_detectors.py` and `tests/test_pdk_base.py`. The fixed adapter tuple left `pdk/base.py` with C-05 |
| C-02 | The pack loader `qmemory_sim/packs.py` | B§8, A§3 rule 4 | C-01, C-04, C-05 | P0 | 3 | ⬜ | Copy. Keep every load rule and its rule number. Replace the docstring's example pack name with a made-up one. The calibration-method check and the adapter check read the registries of C-04 and C-05 in place of the two fixed tuples. Exit: the tests of C-03 pass |
| C-03 | Made-up test packs and the loader's tests | A§4 rule 1, B§2 | C-02 | P0 | 3 | ⬜ | `tests/packs/`: the two made-up packs of `fixtures/engine/examples/`, one variant, and one broken pack per load rule. They were written for the mock, so check them against the real loader first and fix the packs, not the loader. Rewrite the archive's `test_packs.py` on them: same cases, new data. `tests/conftest.py` builds its results tree with made-up run ids. Nothing comes from the archive's `designs/` or `tests/fixtures/` |
| C-04 | The calibration boundary | B§4.2, A§4 rule 4, was V2-02 | C-01 | P0 | 5 | ⬜ | `qmemory_sim/calibration/__init__.py` becomes a registry: the methods in this package plus the entry points of group `qtwin.calibration`. `get(name)` returns a method or raises `MethodUnavailable`. Built in: `ideal` (phases as supplied; new and small) and the published local-variance method, copied from the archive after its chip model classes move to a neutral module `calibration/model.py` (today it imports them from the company's module). A method that is known but not installed is listed with `available: false`. **[proposal, D-B-3]** The company's own method is known here only by the neutral name `company`, which the mock's registry already uses; its internal id never appears in this repository. A pack that names a known method which is not installed loads with a warning, runs with ideal calibration, and says so in its report and in the root attribute `calibration_method`. The forward model: D-B-7. Everything this task finds that the private plug-in must do goes into [`Q_TWIN_CALIBRATION.md`](Q_TWIN_CALIBRATION.md) §4. Exit: the "Calibration" row of B§10; every test passes with no plug-in installed |
| C-05 | The adapter registry | B§7.4, was V2-45, V2-46 | C-01 | P0 | 3 | ✅ | Done 2026-12-10. `qmemory_sim/pdk/__init__.py`: built-ins (`generic_specs` only, copied and cleaned) plus entry points of `qtwin.pdk`. `adapter_names()` is what the pack loader reads (C-02 replaces the old `ADAPTERS` import with it); `adapters()` gives `{name, kind, available}` for K-03; `get_adapter()` raises `AdapterUnavailable` for a missing, broken or non-conforming plug-in; `resolve()` follows the order `--pdk`, `QTWIN_PDK`, `run_pdk`, `adapter` and raises `AdapterNotChosen` when none names one. A plug-in cannot replace a built-in. The foundry-kit modules were not copied. Open: the `generic_specs` version string still names a layout library that is not a dependency (§13) |
| C-06 | The physics modules: `mesh.py`, `thermal.py`, `classical.py`, `photons.py`, `sources.py`, with `tests/test_mesh_cells.py` | B§8 | C-01 | P0 | 3 | ✅ | Done 2026-12-10. `mesh.py`, `thermal.py`, `classical.py`, `photons.py`, `sources.py` and `tests/test_mesh_cells.py` copied; docstrings cleaned, code unchanged apart from one error message that named an internal build step. Published citations kept. Four `__all__` lists carry `# noqa: RUF022` instead of being re-sorted. New `tests/test_physics_modules.py` |
| C-07 | The figure style: `theme/__init__.py`, `theme/report_style.py` | B§2 | R-03 | P0 | 1 | ✅ | Done 2026-12-10. `theme/__init__.py` and `theme/report_style.py` copied, two docstring lines cleaned, values unchanged; `tests/test_report_style.py`. `make lint` and CI now cover `theme/` |
| C-08 | `studies/_run.py`, and studies that take a pack directory | B§4, B§6, was V2-24 | C-02, C-05 | P0 | 3 | ⬜ | Copy. Rewrite the help text of the `--pdk` argument. New arguments `--pack-dir` (a folder with the six files) and `--results-root`, beside `--design`, `--designs` and `--results`, so the command line of B§8 keeps working. `git_commit()` reads `QTWIN_GIT_COMMIT` first and runs `git` only in a source checkout. The root attributes gain `source_id`, `source_version`, `source_commit` (empty without a source) and `calibration_method`. Exit: a study runs from a pack folder outside the repository |
| C-09 | The studies that do not calibrate: S-1, S-8, and the S-6 stub | B§8, B§7.4 | C-03, C-07, C-08 | P0 | 5 | ⬜ | Remove: the default pack names (S-1 loads an internal pack for a reference line; S-8 defaults to two internal packs); fixed gate ids (a study scores the gates that `gates.yaml` gives it by `study:`); the test of an adapter's name in S-1 (it becomes a capability on the adapter); report text that cites internal documents. S-6 and S-8: see D-B-4 and D-B-5. Tests rewritten on the made-up packs. Exit: S-1 runs on the 6-mode example at each corner |
| C-10 | The studies that calibrate a chip: `_chip.py`, S-2, S-3, S-4, S-5, S-7 | B§4.2, was V2-02 | C-04, C-09 | P0 | 8 | ⬜ | All six import the company's module directly today. They change to `calibration.get(method)` with the ideal fallback (C-04); the chip model types come from the neutral module. Remove the constants, comments and report text that cite internal documents. The helpers that S-3, S-4, S-5 and S-7 import from S-2 move to `_chip.py` or `_run.py`. Tests rewritten on made-up packs with small seed counts. Split by study if it does not fit a week. Exit: each study runs on the 6-mode example with no plug-in installed, and its report says ideal calibration was used |
| C-11 | What a run must hold for web | B§3.5, M§3, M§5 | C-09, C-10 | P0 | 5 | ⬜ | Each study writes, beside what it writes today: `summary` as `{line, status, spark, chart}` with `chart` as `{kind: line or bars, x, title, x_label, y_label, unit, threshold, threshold_label, better: higher or lower, y_max}`; gate rows `{gate, corner, predicted, threshold, verdict, status}`, each with a status; the root attributes listed in B§3.5 (the worker passes the project, the pack version and the run id as arguments); `progress` readable from the partial `results.h5` while the study runs. `report_md` keeps the three rules of B§3.5: CommonMark with tables and no raw HTML; every row with a number has a `Status` cell; the footer is a `---` line and a paragraph that starts `Worst evidence label:`. Exit: one test per study checks all of it on a made-up pack |
| C-12 | The readers: `engine/readers.py` | B§2, B§3.5 | C-08 | P0 | 3 | ⬜ | From the archive's `api/readers.py`. Fix the one path that is built from the repository folder and ignores the settings. Every function takes the run folder that `storage.py` (J-06) builds, never a name it joins itself. Keep the file-name safety of `run_file`. Rewrite `test_readers.py` on a made-up results tree |

**Definition of Done (C):** every built study runs from the command line on the made-up packs with no plug-in installed. `make nodata` with the name list finds nothing. The allow-list test of R-07 passes. No test reads a file outside this repository.

---

## 6. Phase T — Service (build step 1)

Goal: the engine answers. It checks the token, knows the tenant, speaks one error shape and reports its health. Web's HTTP client (its task H-01) can be tried against it.

| ID | Task | Ref | Depends | Pri | Est | Status | Notes |
|---|---|---|---|---|---|---|---|
| T-01 | The app: `engine/app.py` with `/v1` mounted | B§2, B§3 | R-04 | P0 | 2 | ✅ | Done 2026-12-10. `engine/app.py`: `create_app(settings)` builds the app, with `/v1` on one router. The OpenAPI, docs and redoc pages are served only in development. `make dev` runs it on port 8001 of the loopback address (the website's own `make dev` uses 8000). An unknown path answers 404 in the error shape |
| T-02 | The service token: `engine/auth.py` | B§3, A§9, was V2-39 | T-01 | P0 | 2 | ✅ | Done 2026-12-10. `engine/auth.py`: `require_token` is a dependency of the `/v1` router itself. The token and, when set, the next token are each compared with `hmac.compare_digest`. Missing, malformed or wrong: 401 `unauthorized` with one fixed body. A test sends every `/v1` call without a token and expects 401, and a planted open route shows the test catches one |
| T-03 | One error shape and the status codes | B§3 | T-01 | P0 | 2 | ✅ | Done 2026-12-10. `engine/errors.py`: `EngineError(status, code, message, details)` and the handlers. A request that does not validate answers 400 `bad_request`; its message is the first problem in plain words and `details` lists each as `{file: "request", path, message}`, the contract's `Problem`. An error nothing handled is logged and answered as 500 `internal` without its text (in `engine/middleware.py`) |
| T-04 | The request id | B§3 | T-01 | P1 | 1 | ✅ | Done 2026-12-10. `engine/middleware.py`: `X-Request-ID` is kept when it is 1 to 64 letters, digits, `.`, `_` or `-`, and made otherwise. It is bound to the log context and returned on every answer, the 500 included |
| T-05 | The database base: SQLAlchemy 2, schema `engine`, its own Alembic history | B§5 | R-04 | P0 | 3 | ✅ | Done 2026-12-10. `engine/db.py` (`make_engine`, `ping`, the metadata of schema `engine`), `alembic.ini` and `migrations/`: the environment creates the schema and keeps the version table inside it; migration 0001 holds the schema only. `make migrate`. PostgreSQL only (D-B-1, taken as accepted with the board): the settings refuse any other database URL. `make db` starts a throwaway PostgreSQL on port 5433 for the tests, and `make test` expects it; a bare `pytest` without `QTWIN_TEST_DATABASE_URL` skips the three database tests |
| T-06 | The tenant scope | B§3, A§9, was V2-39 | T-02 | P0 | 2 | ✅ | Done 2026-12-10. `engine/tenancy.py`: `valid_tenant` accepts a UUID (kept in lower case) or `_examples` and answers 400 otherwise; `TenantQuery` and `TenantPath` read it for a route. A test sends a bad tenant to every call that names a project, a job or a run, and lists the calls that do not refuse it. Moved to K-05, because no table exists yet: the one function through which every query on workflow data filters by tenant. A tenant in a request body comes with K-06 |
| T-07 | `GET /v1/health` | B§3.1, M§4 | T-02, T-05 | P0 | 2 | ✅ | Done 2026-12-10. `engine/api/health.py`. `api_version` is `"1"`; `git_commit` is the setting `QTWIN_GIT_COMMIT`, written at build time, and `unknown` without it. `workers_alive` and `queue_length` are 0 until U-05; `calibration_methods` is `["ideal"]` until C-04. Database not answering: 503 `unavailable`. The 200, 401 and 503 answers validate against the contract |
| T-08 | The contract test harness | B§10, A§4 | T-03, T-07 | P0 | 3 | ✅ | Done 2026-12-10. `tests/contract_tools.py` validates an answer against the schema of its call and status; `tests/route_tools.py` walks the calls an app serves through its OpenAPI description. `tests/test_contract.py`: the engine serves no call outside the contract, and the calls not built yet are exactly the set `NOT_BUILT`. A task that builds a call removes it from that set. The mock's canned answers are not in this repository: the contract is the reference for every shape, and the reference `engine_fake.py` for behaviour |
| T-09 | A reference compose file and a Dockerfile for the engine alone | A§8.1 | T-05, T-07 | P1 | 3 | ✅ | Done 2026-12-10. `Dockerfile`: one image for `engine-api` and the later worker, user `engine` (not root), data folder `/data`; build arguments `QTWIN_GIT_COMMIT` (reported by health) and `QTWIN_VERSION` (the build stops when it differs from the package version); runs `alembic upgrade head` before uvicorn. `.dockerignore` keeps `.env*`, `md/`, `data/`, `.venv` and `.git` out of the build. `compose.yaml`: `engine-api` (port 8000 inside the network, no host port, healthcheck) and `postgres` (no host port); every value from `${VARIABLE}`; the database URL is built from `POSTGRES_*` with the service name as host, so the password must be letters and digits; `engine-worker` is a commented placeholder until J-04. `POSTGRES_*` added to `.env.example`. 13 static checks in `tests/test_compose.py`. Exit test run: the stack came up healthy, health answered 200 with the token and 401 without, from inside the network; everything was removed after |

**Definition of Done (T):** with `.env.example`, `make dev` starts the engine. `GET /v1/health` answers 200 with either token and validates against the contract; without a token it answers 401. In production a short token stops the start. The request id comes back on every answer.

---

## 7. Phase K — Packs and projects (build step 2)

Goal: web's New project page, the builder with its live checks, and Save work on the real engine.

| ID | Task | Ref | Depends | Pri | Est | Status | Notes |
|---|---|---|---|---|---|---|---|
| K-01 | Load a pack from six texts | B§3.3, A§3 rule 3 | C-02 | P0 | 3 | ⬜ | The loader reads a folder today. Add one function that takes `{readme, design, pdk, profile, bench, gates}` as texts and returns the pack or its errors, plus warnings. It writes the texts to a temporary folder and calls the same loader, so there is one code path. `yaml.safe_load` only. Before parsing: a text over 256 kB, or a set that is not the six names, is 400 with `details` naming the file. Exit: the same pack gives the same errors from a folder and from texts |
| K-02 | The key registry | B§3.2, was V2-19 | C-09, C-10 | P0 | 5 | ⬜ | One table in code: for each pack key `{file, path, unit, read_by}`, and for each study `{id, name, corners, needs}`. A study reads its inputs through the `Inputs` helper of `studies/_run.py`, which already records what was read. A test runs each study on a made-up pack and compares the keys it read with `needs`, so the list cannot drift from the code. `schema_version` is `"2.0"`. S-6: see D-B-4 |
| K-03 | `GET /v1/registry` | B§3.2, M§2 | K-02, C-04, C-05 | P0 | 2 | ⬜ | `{schema_version, studies, adapters: [{name, kind, available}], keys, calibration_methods: [{name, available}]}`. No tenant. Web keeps the answer for 60 seconds. `studies[].corners` lists `nominal`, `weak` and `best`; `all` is a job's corner (J-10) |
| K-04 | `POST /v1/packs/validate` | B§3.3, M§2 | K-01, K-02 | P0 | 3 | ⬜ | `{ok, errors: [{file, path, message}], warnings, evidence: {measured, target, calculated, literature, inference}, worst_label, studies: {"S-1": {ready, missing}}}`. It saves nothing and takes no tenant. A pack with errors is a valid request: 200 with `ok: false`. The loader's error (file, line, key, rule, message) maps to `{file, path, message}`. The evidence counts come from the leaves' statuses, the worst label from `labels.worst_label`. Exit: the answer validates against `Validate` in the contract for a good pack, a pack with warnings and a pack with errors; a blank pack lists its load errors |
| K-05 | The tables `project` and `pack_version` | B§5 | T-05 | P0 | 2 | ✅ | Done 2026-12-10. `engine/tables.py` (Core tables on schema `engine`) and migration 0002: `project` (safe-id check; `idempotency_key` with a unique index per tenant among projects not deleted, so a delete frees the key) and `pack_version` (key `(project_id, n)`, JSONB files, form state and validate; a trigger refuses every update). `engine/scope.py`: the one place that adds the tenant filter, leaves deleted rows out, and raises 404 for an id of another tenant; `tests/test_scope.py`. Note for K-06: a user project id must never equal an example's name, because an example's `project_id` is its name |
| K-06 | The project calls | B§3.3, M§2 | K-04, K-05, T-06 | P0 | 5 | ⬜ | `POST /v1/projects` with `from: blank` (201; `example:<name>` works from X-04; `import`: K-09). `GET /v1/projects`, newest first by `updated`. `GET /v1/projects/{project}`: the list item plus `versions: [{n, created}]`. `PATCH` changes the name. `name` is a slug (`[a-z0-9][a-z0-9-]{0,63}`) and need not be unique. `current_version` and `worst_label` are null before a first version; `last_run` is the newest run id or null. A repeated `idempotency_key` returns the first answer and creates nothing |
| K-07 | The version calls | B§3.3 | K-06 | P0 | 3 | ⬜ | `GET …/versions/{n}`: `{n, files, form_state, validate, created}`. `POST …/versions` validates: when `ok`, 201 `{n, validate}` and version n+1 is saved; when not, 200 `{saved: false, validate}` and the key is not used up, so the same key saves once the pack is fixed. A `form_state` over 256 kB is 400. Two saves at once get n and n+1, never the same n |
| K-08 | Contract tests for step 2 | B§10 | K-03, K-06, K-07, T-08 | P0 | 3 | ⬜ | Against the app with made-up packs: every answer validates against the contract; a version is saved only when it validates; a saved version never changes; the same key twice saves once; a save that was not `ok` is not remembered; wrong tenant 404 on every project and version call. The cases are those of the reference `test_engine_fake.py` (`test_saved_versions_never_change`, `test_create_project_idempotent`, `test_save_version_idempotent`, `test_invalid_save_is_not_remembered`, `test_validation_rule`, `test_validate_refuses_wrong_file_set`, `test_rename_project`, `test_wrong_tenant_answers_404`) |
| K-09 | `from: import` on a new project | B§3.3, FT§7 | K-06, web's P-28 | P1 | 2 | 💤 | Not needed for product version 0.0.1: web's import is switched off. Decided by the founder: an import that does not validate answers 422 `pack_invalid` with the error list in `details` and creates nothing. Until this row is built, `from: import` answers 400. When built, the contract gains the 422 (a new MINOR) |

**Definition of Done (K):** a project can be created, renamed and listed; a valid pack saves as version n+1 and an invalid one does not; the registry and `validate` answer from the real loader and the studies' own key lists; the tests of K-08 pass.

---

## 8. Phase J — Jobs, worker, runs (build step 3)

Goal: web's Runs page, the dashboard, the run page and the report PDF work on real results.

| ID | Task | Ref | Depends | Pri | Est | Status | Notes |
|---|---|---|---|---|---|---|---|
| J-01 | The tables `job`, `run`, `usage_event`, `worker` | B§5 | K-05 | P0 | 2 | ✅ | Done 2026-12-10. Tables `job`, `run`, `usage_event`, `worker` and migration 0003. Beyond B§5: `job.log_tail` (the contract needs it stored) and `worker.since` (for `GET /v1/workers`). A trigger sets `job.changed` on every state change. `run` has key `(tenant, run_id)` and no foreign key, so the index can be rebuilt from the files. Migration tests: head on an empty schema, twice, and downgrade. Open for J-07: run headers need more than B§5's columns (§13) |
| J-02 | The job calls | B§3.4, M§3 | J-01, K-07 | P0 | 5 | ⬜ | `POST /v1/jobs`: 201 `{job_id, state: "queued", position}`. 400 when `seeds` or `limits.run_max_s` is under 1, or the study or corner is not known. 404 for an unknown project or version. 422 `study_not_ready` with `details` naming the missing keys, read from the version's stored `validate`. A repeated `idempotency_key` returns the first job and queues nothing. `GET /v1/jobs`: newest first by `created`; filters `project`, `state`, `changed_since` (created, started or finished at or after that time). `GET /v1/jobs/{job_id}`: the job object of B§3.4. `POST /v1/jobs/{job_id}/cancel`: a queued job becomes `cancelled` at once and its `started` stays null; a running job gets `cancel_requested`; a finished job answers 409 `finished` |
| J-03 | The queue: claim, fairness, position | B§4, was V2-25 | J-01 | P0 | 3 | ⬜ | A worker claims the oldest queued job with `SELECT … FOR UPDATE SKIP LOCKED`. Fairness as B§4 proposes (D-B-6): a tenant with a job running waits while another tenant's job is queued. `position` is the place in the whole queue, 1 is next, and null once the job runs. Exit: two workers on two connections never claim the same job |
| J-04 | The worker loop: `engine/worker.py` | B§4, B§4.1, was V2-25 | J-03, J-06, C-08, C-10 | P0 | 8 | ⬜ | `python -m engine.worker` runs `QTWIN_WORKER_SLOTS` slots, one job each. For a job: write `started` and the worker id; copy the version's six files to `data/jobs/<job_id>/pack/`; run the loader (a load error ends the job as `failed`, `pack_invalid`); start `python -m studies.sN --pack-dir … --results-root … --corner … --seeds … --workers <QTWIN_WORKER_CORES>` in its own process group, with `nice`; read `progress` from the partial `results.h5` and update the row; on exit write `run_s`, `done` or `failed`, a `usage_event`, and index the run (J-07). `seeds` arrives as a count; the study's `base:count` form gets a fixed base, so a run can be repeated. The child process gets a small environment with no token and no database URL. A run reads its pack folder and the source cache only. Split this row if it does not fit a week |
| J-05 | Time limit, cancel, lost worker, out of memory | B§4, B§4.1, FT§4.5 RUN-06 | J-04 | P0 | 5 | ⬜ | A timer set to `limits.run_max_s` kills the job's whole process group: `failed`, `time_limit`, `run_s` is the limit, `log_tail` says the run was stopped at its time limit, and no run is written. `cancel_requested`: the worker kills the group and sets `cancelled`. A worker writes a heartbeat every `QTWIN_WORKER_HEARTBEAT_S`; a `running` job whose worker has been silent past the timeout becomes `failed`, `worker_lost`, and is not run again. A study killed by the kernel ends as `failed`, `memory`. Any other exit that is not zero is `study_error`, with the last lines of `run.log` in `log_tail` |
| J-06 | Storage paths: `engine/storage.py` | B§6, was V2-18 | R-04 | P0 | 2 | ✅ | Done 2026-12-10. `engine/storage.py`: `valid_id()` (letters, digits, `.`, `_`, `-`, at most 128 characters, never `.` and never containing `..`; else 400), `Storage` with builders for the B§6 layout, and `run_file()` (a name outside the contract's pattern is 404). A symlink anywhere below the data root raises `UnsafePath`, a 404 that shows no path. Open for J-04 and J-09: open files with `O_NOFOLLOW` against a link planted between check and use |
| J-07 | Run ids and the run index | B§3.5, B§5 | J-04 | P0 | 3 | ⬜ | The run id keeps today's form (date and time, study, project name, corner) and gains a suffix when a second run starts in the same minute. It is unique within a tenant and safe as one URL path segment. When a job is `done`, a `run` row is written and `run_id` is set on the job; the run is readable from that moment. The files are the record: a function rebuilds the index from them, with a test |
| J-08 | The run calls | B§3.5, M§3, M§5 | J-07, C-11, C-12 | P0 | 5 | ⬜ | `GET /v1/runs` with `tenant`, `project`, `study`, `corner`: run headers, newest first, from the index. `GET /v1/runs/{run_id}` with `tenant` and `project`: `{attributes, gates, summary, compare, files: [{name, bytes, type}], report_md}`; 404 when the run is not of that project. The engine computes no verdict when reading: it returns what the study wrote. `compare` is null except for S-8. `files` lists `run.log` when it exists |
| J-09 | The run files | B§3.5 | J-08, J-06 | P0 | 2 | ⬜ | `GET /v1/runs/{run_id}/files/{name}`: only a name of the contract's pattern (`fig_*.svg`, `results.csv`, `results.h5`, `run.log`) that is in the run's `files`; anything else is 404. The content type comes from the name. The bytes are streamed |
| J-10 | `corner: all` as one job and one run | B§3.4, B§3.5 | J-04 | P0 | 3 | ⬜ | Web sends one job with `corner: all` and counts it as three runs. The study's command line accepts `all` today but writes three run folders. Here it writes one run whose corner is `all`; its gate rows name each corner, or `all` for a value that holds at every corner. The contract's text says that `all` is a job's corner although the registry lists three |
| J-11 | Worker tests | B§10 | J-05 | P0 | 5 | ⬜ | The "Worker" row of B§10 on a small made-up study: queued to done; a run stopped at `run_max_s` ends as `time_limit` and its whole process group is gone; cancel kills every process; a lost worker; a study started with `--workers k` runs no more than k processes. They need PostgreSQL (R-06) |
| J-12 | Contract tests for step 3 | B§10 | J-02, J-08, J-09, T-08 | P0 | 3 | ⬜ | Every answer validates against the contract. The cases of the reference `test_engine_fake.py`: `test_job_lifecycle`, `test_queue_positions`, `test_create_job_idempotent`, `test_cancel_queued`, `test_cancel_running`, `test_cancel_finished_answers_409`, `test_study_not_ready_answers_422`, `test_missing_version_answers_404`, `test_bad_seeds_answers_400`, `test_list_jobs_filters`, `test_list_jobs_changed_since_keeps_unfinished`, `test_done_run_detail`, `test_run_of_another_project_answers_404`, `test_a_run_is_stopped_at_run_max_s`. Wrong tenant 404 on every job, run and file call |

**Definition of Done (J):** a job sent for a saved version runs a real study and ends as `done` with a run that web's run page can show: header, gate rows, figure data, report text and files. A run over its time limit, a cancelled run and a lost worker each end in the state B§3.4 names. No process of a finished job is left running.

---

## 9. Phase X — Examples (build step 4)

Goal: the example dashboards, the Example packs group on My projects, and "start from an example".

| ID | Task | Ref | Depends | Pri | Est | Status | Notes |
|---|---|---|---|---|---|---|---|
| X-01 | `python -m engine.examples load <folder>` | B§6, FT§4.8 OPS-04 | K-07 | P0 | 3 | ⬜ | Reads example packs from a folder on the server named on the command line, never from the repository. Each becomes a project of the tenant `_examples` whose `project_id` is its name. A pack that does not validate is refused with its error list. Loading again adds a version only when the files changed |
| X-02 | `python -m engine.examples run` | B§6 | X-01, J-04 | P0 | 2 | ⬜ | Queues every ready study of each example's newest version, at each corner, through the ordinary queue. Prints the job ids |
| X-03 | `_examples` is read-only through the ordinary calls | B§3.6 | X-01, J-08 | P0 | 2 | ⬜ | The read calls answer for `tenant=_examples` as for any tenant: the project with its versions, a version, the jobs of a project, the runs, one run and its files. Nothing can be written there: a write call on `_examples` answers as the mock does (see the reference `engine_fake.py`), and a delete removes nothing. No tenant from web can equal `_examples`, because web sends UUIDs (T-06) |
| X-04 | `GET /v1/examples`, `GET /v1/examples/{name}`, and a project from an example | B§3.6, B§3.3, M§1 | X-03, K-06 | P0 | 3 | ⬜ | `GET /v1/examples`: `[{name, version, modes, adapter, worst_label}]`. `GET /v1/examples/{name}`: `{name, files, runs: [run header]}`. Web reads both on every visit to My projects, so they answer from the database and the index and open no result file. `POST /v1/projects` with `from: example:<name>` saves the six files of the example's newest version as version 1; an unknown example is 400 |
| X-05 | The two made-up example packs run for real | B§3.6, A§4 | C-03, C-10 | P1 | 2 | ⬜ | The packs in `fixtures/engine/examples/` were written for the mock. Make them give a sensible result in every built study at every corner: change the packs, keep them made-up. They are then the test packs (C-03) and, copied to the server's folder by the operator, the hosted examples. Tell web which files changed, because its fixtures hold the same packs |

**Definition of Done (X):** on a fresh database, `load` and `run` produce the two example projects with a run for every built study. The cases `test_examples`, `test_examples_tenant_serves_runs` and `test_a_copy_of_an_example_runs_with_the_examples_gate_values` of the reference tests pass against the engine.

---

## 10. Phase U — Tenants (build step 5)

Goal: web's storage check, the account export, account deletion and the operator's `status`.

| ID | Task | Ref | Depends | Pri | Est | Status | Notes |
|---|---|---|---|---|---|---|---|
| U-01 | `GET /v1/tenants/{tenant}/usage` | B§3.8, M§4 | J-04 | P0 | 3 | ⬜ | `{runs, run_s, storage_bytes, by_project: [{project, runs, run_s, storage_bytes}]}`. `storage_bytes` is what the tenant stores now (pack versions and results), whatever `from` and `to` say. `runs` and `run_s` count the jobs that started between the two dates (UTC days, both included; all time when left out). Web asks once a minute at most, so it must answer without walking every file: the `run` rows hold their bytes |
| U-02 | `GET /v1/tenants/{tenant}/projects/{project}/archive` | B§3.8, M§4 | J-08 | P0 | 3 | ⬜ | A `.zip`, streamed: one folder named after the project, `v<n>/` with the six files of each version, `runs/<run_id>/` with `report.md` and the run's files. Web copies it unchanged into the account export |
| U-03 | `DELETE /v1/tenants/{tenant}/projects/{project}` | B§3.8, M§6 | J-05 | P0 | 3 | ⬜ | Cancels the project's running jobs first, then removes its versions, jobs, runs and files, and frees the key it was created with. 204. A project that is already gone answers 404, which web counts as done. On `_examples` it removes nothing |
| U-04 | `DELETE /v1/tenants/{tenant}` | B§3.8, was V2-32 | U-03 | P0 | 3 | ⬜ | Cancels the tenant's running jobs first, then removes every row and every file of the workspace. 204, and safe to repeat: a tenant with nothing left answers 204 again. On `_examples` it removes nothing |
| U-05 | `GET /v1/workers`, and the real numbers in health | B§3.1 | J-04 | P1 | 2 | ⬜ | `[{id, state: idle or busy, job_id, since}]` from the `worker` table. `workers_alive` in health counts the workers with a fresh heartbeat; `queue_length` counts the queued jobs |
| U-06 | Tests for step 5 | B§10 | U-01, U-02, U-03, U-04 | P0 | 3 | ⬜ | The "Deletion" row of B§10: deleting a tenant removes its rows and every file under it, and running jobs are cancelled first. The cases `test_usage`, `test_archive`, `test_delete_project`, `test_delete_tenant` and `test_create_project_key_after_delete` of the reference tests. Every answer validates against the contract |

**Definition of Done (U):** after a tenant is deleted, no row and no file of it is left, and a second delete answers the same. Usage answers quickly on a tenant with many runs. The archive opens and holds every version and every run.

---

## 11. Phase W — With web

Goal: web switches from its mock to this engine (its tasks H-01 to H-04) without another change here.

| ID | Task | Ref | Depends | Pri | Est | Status | Notes |
|---|---|---|---|---|---|---|---|
| W-01 | Publish the contract: `contract/openapi.yaml` 1.1.0 | A§4, FT§2 | K-08, J-12, U-06 | P0 | 3 | ⬜ | Give each of the 25 calls an `operationId` (the names of web's client methods: `health`, `workers`, `registry`, `list_projects`, `create_project`, and so on). Correct what §13 lists. `info.version` becomes `1.1.0`. A short `contract/CHANGES.md` says what differs from web's draft, for its H-02. From then on a new field or call is a MINOR |
| W-02 | Web's own cases pass against the engine | B§10 | W-01 | P0 | 5 | ⬜ | The "Web's cases" row of B§10. Every case of the two reference test files that is about the engine's behaviour (not about the mock's clock or its store file) runs over HTTP against the app. The test of T-08 that lists unbuilt calls now fails on any call that is missing, except the two sources calls (F-04) |
| W-03 | The engine image at a release tag | A§4, A§8.1, was V2-61 | W-02 | P0 | 3 | ⬜ | Built from this repository at a tag, with `QTWIN_GIT_COMMIT` and the version written in at build time. It stays in a private registry until publication day. The registry's name is a CI setting, not a value in the repository. Whether the hosted image also installs the private plug-in is N-5; the image built here never does |
| W-04 | Changing the token without downtime | B§3 | T-02 | P1 | 1 | ✅ | Done 2026-12-10. `tests/test_token_change.py` walks the three steps (current only, both, next only) and was seen to fail when the engine accepted one token. The README has a "Changing the token" section |
| W-05 | The report text of every study | B§10, B§3.5 | C-11 | P0 | 3 | ⬜ | The "Report text" row of B§10: one test runs each built study on a made-up pack and checks its `report_md` against the three rules, with the same checks web applies, so web never refuses a report the engine wrote |
| W-06 | Security review of the engine | A§9, was V2-35 | W-02 | P0 | 3 | ⬜ | One pass with a written result: no route without the token; no data route without the tenant; path safety on every file call; `yaml.safe_load` everywhere; the size limits; a run cannot reach the network or read the engine's settings; no secret in a log line; the image runs as a user that is not root |

**Definition of Done (W):** web pins this repository's contract and image, runs its contract tests against the image, and switches to `QTWIN_ENGINE_MODE=http`. Its phase H passes.

---

## 12. Phases F and L — deferred

Not built for product version 0.0.1 (FT§7). The rows are a record of what comes later.

| ID | Task | Ref | Status |
|---|---|---|---|
| F-01 | The source schema: `engine/sources/manifest.py` | B§7.1, was V2-42 | 💤 |
| F-02 | The registry file and `python -m engine.sources sync`, `list`, `check` | B§7.2, B§7.3, was V2-43 | 💤 |
| F-03 | The built-in `source` adapter | B§7.4, was V2-44 | 💤 |
| F-04 | `GET /v1/sources` and `GET /v1/sources/{id}/versions/{version}` | B§3.7 | 💤 |
| F-05 | The first foundry kit as a plug-in under `qtwin.pdk`, and the first external source | B§7.5, B§7.6, was V2-46, V2-47 | 💤 waits for N-7 |
| F-06 | Snapshot tests for every adapter and source version, with made-up values | B§7.4, was V2-48 | 💤 |
| L-01 | The local read-only viewer, `viewer/`, from the archive's dashboard and report rendering | A§4, was V2-60 | 💤 |
| L-02 | The theme package: tokens, CSS, fonts with their licence notice, the generator of `report_style.py` | A§4, B§2 | 💤 |

---

## 13. Found while preparing

| # | Found | Goes to |
|---|---|---|
| 1 | The draft contract has no `operationId` on any call | W-01 |
| 2 | The draft contract was written from BACKEND.md 2.3. Its `POST /v1/projects` lists only 201 and 400 and still says an import saves version 1 when it validates. The decided rule is 422 and nothing created (B§3.3) | K-09, W-01 |
| 3 | `corner: all` is a valid corner of a job, but each study in the registry lists three corners. The archive's studies accept `all` and write three run folders, where B§3.4 wants one run | J-10, K-03 |
| 4 | The mock's canned answers were copied and then removed (founder, 2026-12-10). Only the two made-up packs stay; the contract holds the shapes | T-08 |
| 5 | The pack loader checks the calibration method against a fixed list that includes the company's own method by its internal id | C-04, D-B-3 |
| 6 | The published local-variance method imports its chip model from the company's module | C-04 |
| 7 | Six studies import the figure style from `theme` | C-07 before C-09 |
| 8 | The studies read the commit by running `git`, which an image does not have | C-08, T-07 |
| 9 | S-6 is a stub in the archive that raises "not implemented", while the mock's registry lists it as a study that can run | D-B-4 |
| 10 | S-8 compares designs and defaults to two internal packs, while a job names one project and one version | D-B-5 |
| 11 | The two made-up example packs ask for a calibration method that the archive lists as not built | C-04 (the ideal fallback), X-05 |
| 12 | ARCHITECTURE names no port for the engine; the contract's server address uses 8000 | T-09 |
| 13 | ARCHITECTURE says the rows V2-58, V2-60 and V2-61 were still to be written into the old task list | N-6, L-01, W-03 |
| 14 | For the website's board, not this one: its test `test_contract.py` reads two section headings of BACKEND.md, so they must not be renamed; its copy of `fixtures/engine/runs/run.log` is ignored by git there (`*.log`), so a fresh clone lacks it; the licence text in its own app differs from the public licence page | the website's board |
| 15 | From wave 1: the run headers web reads (B§3.5) need more than the `run` table holds today (adapter, seeds, verdict, summary and others). Proposal: J-07 adds a JSONB `attributes` column with the root attributes, so listing runs opens no result file | J-07 |
| 16 | From wave 1: the `generic_specs` adapter's version string names a layout library that is not a dependency. It is written into every result, so changing it changes what runs record. Proposal: change it to `pack values only` before the first real run | C-08 |
| 18 | From D-B-5: S-8 compares several projects of one workspace, while a job names one project and one version. `POST /v1/jobs` needs a way to name the others (a list of `{project, version}`), each checked against the job's tenant | J-02, C-09, W-01 |
| 17 | From wave 1: the copied physics keeps three published citations, one of which names a company in the phrase "QuiX definition" of amplitude fidelity | founder, at R-10 |

---

## 14. Needs your action

Things only the founder can do. An item is added when work needs it and removed when it is done.

| # | Action | Why | Where | Added | Status |
|---|---|---|---|---|---|
| N-1 | Give the licensor's legal name and the year for the `LICENSE` notice | The licence text needs both | R-08 | 2026-12-10 | ✅ 2026-12-10: Q-Memory Ltd |
| N-2 | Decide the contributor agreement: which form, or no outside contributions at first (D-V2-8) | `CONTRIBUTING.md` says it | R-08 | 2026-12-10 | ✅ 2026-12-10: closed at first; no pull requests until a contributor agreement exists |
| N-3 | Say whether the GitHub repository is private until publication day | If it is public already, nothing is pushed before the audit. It could not be checked from the laptop | R-10 | 2026-12-10 | ✅ 2026-12-10: public. The founder pushed `dev`; the audit of R-10 now reads what is already published |
| N-4 | Sign off the publication audit | The history is never rewritten, so the first push that carries code is final | R-10 | 2026-12-10 | ⬜ |
| N-5 | Decide whether the hosted engine installs the private calibration plug-in (D-V2-2) | Only the hosted image depends on it; the code here runs without it | W-03 | 2026-12-10 | ⬜ |
| N-6 | Rename the old repository to the internal archive and point the batch server at it (was V2-58) | The old remote still carries this repository's name under another owner | — | 2026-12-10 | ⬜ |
| N-7 | Check the foundry's terms before any foundry number enters a source repository | B§7.5: until then no such data is held anywhere | F-05 | 2026-12-10 | 💤 after launch |
| N-8 | Add the repository secret `NODATA_TERMS` on GitHub, with the lines of `md/platform/nodata_terms.txt` | The name search runs in CI only with it; until then CI runs the other searches and says the name search was skipped | R-05, R-06 | 2026-12-10 | ⬜ |
| N-9 | Create the private repository `q-twin-calibration`, at the end of this project, from the needs list | Until then the closed method exists only in the internal archive. The list grows as the backend is built | [`Q_TWIN_CALIBRATION.md`](Q_TWIN_CALIBRATION.md) §4, §6 | 2026-12-10 | ⬜ |
| N-11 | Give the GitHub noreply address (`<id>+<user>@users.noreply.github.com`, in GitHub's e-mail settings) | This repository's git e-mail is set to a placeholder without the id, so new commits do not carry a personal address; the commits already pushed keep theirs | Local git settings | 2026-12-10 | ⬜ |
| N-10 | Enter the company's own packs into its workspace on the server, through the website | They are never in a repository; the internal archive holds them until then. A pack that names the closed method by its internal id gets the public name on the way | The website, once the engine runs (after W-03) | 2026-12-10 | ⬜ |

---

## 15. Open decisions that block tasks

| Decision | What | Blocks | Owner | Status |
|---|---|---|---|---|
| D-V2-1 | The licence of this repository | R-08 | Founder | ✅ taken as closed 2026-12-10: FSL-1.1-ALv2, as the public licence page states |
| D-V2-8 | Contributor agreement | R-08 (`CONTRIBUTING.md`) | Founder | ✅ closed 2026-12-10 for now: no outside pull requests until an agreement exists; to be decided again before contributions open |
| D-V2-2 | The private calibration plug-in on the hosted engine | W-03 (the hosted image only) | Founder | ⬜ N-5. Proposal in A§10: ideal calibration only at first |
| D-B-1 | PostgreSQL is the only database, in development and tests too | T-05 | Founder | ✅ taken as accepted with the approval of the board, 2026-12-10; built in T-05 |
| D-B-2 | The no-data check reads the internal names from a private file or CI secret, so the public script does not list them | R-05 | Founder | ✅ taken as accepted with the approval of the board, 2026-12-10; built in R-05 |
| D-B-3 | The company's own calibration method is called `company` in this repository, as in the mock. A pack that names a known method which is not installed loads with a warning and runs with ideal calibration | C-04, C-02 | Founder | ✅ closed 2026-12-10 by the founder: as written |
| D-B-4 | S-6 is not built. (a) List it in the registry and answer `ready: false` for every pack; (b) leave it out of the registry until it is built | K-02, C-09 | Founder | ⬜ Recommended: (a), so web's study lists stay valid. 2026-12-10: the founder asked whether users can create their own study type. Not in this design: a study is code, and the hosted engine never runs code a user sends; users shape a study through their pack (gates, thresholds, corners, seeds). A new study type comes as code in this repository or on a self-hosted engine. Still open |
| D-B-5 | What S-8 compares when a job names one project and one version: (a) the version against the same project's previous version; (b) the version against a named example; (c) S-8 is not offered on the hosted engine for 0.0.1 | C-09, K-02 | Founder | ✅ closed 2026-12-10 by the founder: S-8 compares only projects of the job's own workspace. The job names the projects and versions to compare; every one must belong to the job's tenant, or the job is refused with 404 and nothing about the other project is shown. An example is compared only through a project started from it. A job naming several projects is a change to `POST /v1/jobs` (§13 row 18) |
| D-B-6 | Fairness: oldest first, but a tenant with a job running waits while another tenant's job is queued | J-03 | Founder | ✅ closed 2026-12-10 by the founder: fair share, as written |
| D-B-8 | The archive's CI check on excluded dependencies lists vendors and their packages by name. (a) Publish it with neutral wording; (b) keep the list in a private file, as the name list is kept; (c) leave the check out | R-06 (that one step) | Founder | ✅ closed 2026-12-10 by the founder: (c). No package is excluded by name; the studies run on the data the workspace holds |
| D-B-7 | The forward model (the powers a chip gives for given settings) sits in the company's module today, and the public studies need it to simulate a chip even with ideal calibration | C-04, C-10 | Founder | ✅ closed 2026-12-10 by the founder: public. The chip model data class and the function that computes the powers from the public mesh and heater models move to `qmemory_sim/calibration/model.py`; fitting, its parameter packing, crosstalk handling, refitting, phase matching and programming stay in the private plug-in |

---

## 16. Old ids

The task list of 7 December is in the internal archive. Its engine rows are replaced by this board.

| Old id | Old header | Here |
|---|---|---|
| V2-01, V2-03 | Publication audit; public repository from a clean history | R-10 |
| V2-02 | Calibration behind a plug-in interface | C-04, C-10 |
| V2-04 | Licence and community files | R-08 |
| V2-05 | Dependency licence report in CI | R-06 |
| V2-18 | Per-project storage and readers | J-06, C-12 |
| V2-19 | Pack schema registry | K-02 |
| V2-23 | Start from an example | X-04 |
| V2-24 | Studies take a pack directory and a results root | C-08 |
| V2-25 | Job queue and worker | J-03, J-04 |
| V2-32 | Legal pages, export and delete (the engine's part) | U-02, U-04 |
| V2-34 | Test suite and CI (the engine's part) | T-08, K-08, J-12, U-06, W-02 |
| V2-35 | Security review before launch (the engine's part) | W-06 |
| V2-37 | Split the old `api/` into web and engine | T-01 (new code; the web half is done in the website repository) |
| V2-38 | Engine API v1: registry, validate, jobs | T-07, K-03, K-04, J-02 |
| V2-39 | Service token and tenant scoping | T-02, T-06 |
| V2-40 | Results and examples through the API | J-08, J-09, X-04 |
| V2-41 | Usage reporting and tenant calls | U-01 to U-04 |
| V2-42 to V2-44 | Source schema; registry and sync; the `source` adapter | F-01, F-02, F-03 |
| V2-45 | Adapter registry and the `qtwin.pdk` entry point | C-05 |
| V2-46, V2-47 | Remove the foundry-kit coupling; first external source | C-05 (no built-in default), F-05 |
| V2-48 | Adapter snapshot tests | F-06 |
| V2-49 to V2-57 | Web work | Done in the website repository under its own ids |
| V2-58 | Rename the old repository to the internal archive | N-6 |
| V2-60 | Local viewer | L-01 |
| V2-61 | Engine image | W-03 |

---

## 17. Suggested order

| Sprint | Focus | Tasks |
|---|---|---|
| 1 | The repository and build step 1 | R-03 to R-07, R-11, T-01 to T-08 |
| 2 | The clean copy, first half; the reference compose file | C-01 to C-08, T-09, R-09 |
| 3 | The studies; build step 2 | C-09 to C-12, K-01 to K-08 |
| 4 | Build step 3 | J-01 to J-12 |
| 5 | Build steps 4 and 5 | X-01 to X-05, U-01 to U-06 |
| 6 | With web | W-01 to W-06, R-08, R-10 |

R-08 moves earlier as soon as N-1 is answered. R-10 comes before the first push that carries code, whenever that is.

---

## 18. Change log

| Version | Date | Change |
|---|---|---|
| 0.0.1 | 2026-12-10 | First version. The hand-over material is taken from the website repository (§2) and the ignore rules are set (R-01, R-02). Of the mock's fixtures only the two made-up packs are kept. 78 rows in ten phases; nothing else is built. Six proposals wait for the founder (D-B-1 to D-B-6) |
| 0.0.1 | 2026-12-10 | (also) N-9 and N-10 added. [`Q_TWIN_CALIBRATION.md`](Q_TWIN_CALIBRATION.md) started: the needs list for the private calibration plug-in. D-B-7 added: where the forward model lives. The operator-tools document is no longer among the copies (founder): its references are removed |
| 0.0.1 | 2026-12-10 | (also) The board is approved by the founder. Phase R built: R-03, R-04, R-05, R-07 and R-11 done, R-06 in review. D-B-2 accepted with the board. D-B-8 added: the check on excluded dependencies |
| 0.0.1 | 2026-12-10 | (also) Build step 1: T-01 to T-08 done, T-09 open. D-B-1 accepted with the board. Hand-over notes added to §0 for the next implementer |
| 0.0.1 | 2026-12-10 | (also) R-08 done: `LICENSE` (FSL-1.1-ALv2, Q-Memory Ltd), `SECURITY.md`, `CONTRIBUTING.md` (closed at first); N-1 and N-2 answered. Wave 1 of the parallel build started: T-09, R-09, W-04, C-01, C-05, C-06, C-07, J-06, K-05, J-01 in progress. D-B-3 and D-B-6 closed by the founder; D-B-7 chosen (a), waiting for a yes on the two pieces; D-B-4 and D-B-5 still open |
| 0.0.1 | 2026-12-10 | (also) Wave 1 merged: T-09, R-09, W-04, C-01, C-05, C-06, C-07, J-06, K-05, J-01 done (five agents in parallel, each in its own worktree and test database; 333 tests pass). §13 rows 15 to 17 added |
| 0.0.1 | 2026-12-10 | (also) The founder pushed `dev`; the repository is public (N-3). CI passed on its first run, so R-06 is done. N-11 added: a placeholder git e-mail for new commits. Hand-over notes: J-03 can start; K-06 and K-07 also wait for K-04 |
| 0.0.1 | 2026-12-10 | (also) The founder's rule, one workspace, one tenant, added to §0. D-B-5 closed: S-8 compares within the job's own workspace only (§13 row 18). D-B-8 closed: no package is excluded by name, so the archive's check is never copied |
