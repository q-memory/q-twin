# q-twin engine

The engine of q-twin, a digital twin for programmable photonic meshes. It is a service with an internal HTTP API
(`/v1`), a PostgreSQL database and, later, a worker that runs studies. A website in front of it holds the users;
the engine holds the work.

> **Early state.** Version 0.0.1. Today the service starts, checks its token, migrates its database and answers
> `GET /v1/health`. The physics, the pack loader, the studies, the job queue and the worker are being added.
> `contract/openapi.yaml` is the draft of the whole API.

## What the engine is

The engine holds every piece of workflow data and does every calculation. It stores a workspace's projects and
their pack versions, validates packs, runs studies, and stores and serves the results. It knows a tenant (the
website's workspace id) as an opaque string, and nothing about users, e-mail addresses, plans or money.

| It does | It does not |
|---|---|
| Store projects and their pack versions | Know who a user is, or which plan a workspace holds |
| Validate a pack | Decide whether a run is allowed, or count runs against a plan |
| Queue, run and cancel runs, and stop a run at its time limit | Render HTML or PDF: the website does both from what the engine returns |
| Store and serve results and example projects | Fetch anything from outside during a run |
| Report runs, run time and storage per tenant | Keep any user data in this repository: all of it lives in the database and the data folder |

Every `/v1` call needs the service token (`Authorization: Bearer <token>`); no route is public. Every call that
touches workflow data names a tenant, and an id that belongs to another tenant answers 404.

## Running the engine

You need Docker with Compose. The reference compose file `compose.yaml` runs the engine alone with its own
PostgreSQL. Every value in it comes from a variable; `.env.example` holds development values for all of them.

```sh
docker compose --env-file .env.example up -d --build
```

The `engine-api` container brings the database to the latest migration (`alembic upgrade head`), then serves on
port 8000 of the compose network. No service publishes a port on your machine: a client joins the compose network
and calls `http://engine-api:8000`. To call the health check from inside the network:

```sh
docker compose --env-file .env.example exec engine-api python -c "import os, urllib.request as u; \
print(u.urlopen(u.Request('http://127.0.0.1:8000/v1/health', \
headers={'Authorization': 'Bearer ' + os.environ['QTWIN_ENGINE_TOKEN']})).read().decode())"
```

Stop it and remove its volumes with `docker compose down -v`.

For your own settings, copy `.env.example` to `.env` (git ignores it), change the values and pass
`--env-file .env`. A variable set in the shell wins over the file. To record the commit and the version in the
image, set them when you build:

```sh
QTWIN_GIT_COMMIT=$(git rev-parse --short HEAD) QTWIN_VERSION=0.0.1 docker compose --env-file .env up -d --build
```

The build stops when `QTWIN_VERSION` is not the package's own version. `make image` builds the image
`q-twin-engine:<version>` from the working tree with both values taken from git: the commit (marked `-dirty` when
the working tree has changes) and, at a release tag `v<version>`, the tag's version, elsewhere the package's own.
Compose then runs that image when `QTWIN_VERSION` names the same version and `--build` is left out:
`make image && QTWIN_VERSION=0.0.1 docker compose --env-file .env up -d`.

The image installs its Python dependencies only from `constraints/engine.txt`, a lock with the hash of every file
(`pip install --require-hashes`), and builds the engine with nothing fetched. `make lock` writes the lock with `uv`
from `pyproject.toml` (the `engine` and `sentry` extras) and `constraints/build.in` (the build backend), for
Python 3.12 on Linux; it keeps the pins that still fit, and `make lock LOCK_FLAGS=--upgrade` takes the newest
versions. CI audits the lock with `pip-audit`. The base image is pinned by digest in the `Dockerfile`, with the
two commands that move it. The image holds the error-report library, so `SENTRY_DSN` alone switches reports on,
and no calibration plug-in. The image runs as a user without root rights (uid 10001). The worker service, `engine-worker`, is the same image with the command `python -m engine.worker`; it runs
the queued jobs, answers no request and is given no service token. Set its CPU and memory caps with
`QTWIN_WORKER_CPUS` and `QTWIN_WORKER_MEMORY` (below).

### On a server: from a loaded image

A server needs no checkout of this repository. Copy the image there (`docker save q-twin-engine:<version>` on the
build machine, `docker load` on the server), and put two files in a folder: `compose.yaml` and a settings file with
`QTWIN_ENV=production`, `QTWIN_VERSION` naming the loaded image, a token of at least 32 characters, the database
values and `QTWIN_EXAMPLES_DIR`. Then:

```sh
docker compose --env-file .env up -d --no-build
```

A server's own file of changes (a published port, the API's processes) goes on top with a second `-f`; compose
merges it into `compose.yaml`. `make test-image` starts the engine exactly so, from an empty folder, and checks it.

### Operator commands: the example projects

The example projects are packs in a folder, loaded into the reserved workspace `_examples` and run like any other
job. `engine-api` mounts the folder named by `QTWIN_EXAMPLES_DIR` read-only at `/examples`. The setting is
required; `.env.example` names this repository's made-up packs (`fixtures/engine/examples`). On a server, set it to
the server's own folder of example packs, one sub-folder per pack. Then, in this order:

```sh
docker compose --env-file .env exec engine-api python -m engine.examples load /examples
docker compose --env-file .env exec engine-api python -m engine.examples run
```

1. `load` validates each pack and stores it as a new version of its example project when its files changed; a pack
   with errors is listed and refused, the others are still loaded.
2. `run` queues every study the newest version is ready for, at each corner, and prints one line per job.
3. `engine-worker` runs those jobs and indexes each run when it ends; the examples then show their results.

Run `load` again after changing a pack, then `run`.

### Operator commands: after a restore

A backup is a dump of the database and a copy of the data folder, taken one after the other while the engine
works, so the two do not match exactly. Restore the database, then the data folder, then, before starting the
engine:

```sh
docker compose --env-file .env run --rm --no-deps engine-api python -m engine.restore check
docker compose --env-file .env run --rm --no-deps engine-api python -m engine.restore prune
```

`check` lists the indexed runs whose folder is not in the data folder and changes nothing (exit 1 when there are
some). `prune` removes those index rows, one log line each; it refuses when the data folder holds no run at all,
which is a volume that is not mounted. A run folder that no index row names is left alone. Then start the engine:
a job the backup holds as running ends as `worker_lost`, and the queued jobs run.

### Without Docker

Python 3.12 or later and `uv`:

```sh
make install          # .venv with the engine and its development tools
make db               # a throwaway PostgreSQL for the tests, on 127.0.0.1:5433
make check            # lint, import rules, no-data check, tests
cp .env.example .env  # then point QTWIN_ENGINE_DATABASE_URL at a PostgreSQL you run
make migrate && make dev
make worker           # in a second terminal: runs the queued jobs; Ctrl-C stops it cleanly
```

`make dev` serves on `http://127.0.0.1:8001`, with the API documentation at `/docs` in development.

## Running a study from the command line

A study runs without the service: it reads one pack folder (the six pack files) and writes a run folder on disk.
Built so far: S-1, drive envelope and loss, and S-8, the comparison of several packs' runs. S-6 is listed and
answers that it is not available yet. The studies that calibrate a chip follow. `tests/packs/` holds made-up
packs only; `demo-mesh-6` is a 6-mode example.

After `make install`:

```sh
.venv/bin/python -m studies.s1_drive --pack-dir tests/packs/demo-mesh-6 --results-root /tmp/qtwin-results --corner all
```

Each run is written to `<results-root>/s1/<run id>/` with `report.md`, `results.h5`, `results.csv` and
`fig_loss.svg`, and the command prints the folder. `--corner` is `nominal`, `weak`, `best` or `all` (one run of
the three corners, its figures named per corner, as `fig_loss_weak.svg`; S-7 and S-8 refuse it). `--pdk` names an adapter; without it `QTWIN_PDK`, then the pack's `pdk.yaml`, decide. The one adapter built
in is `generic_specs`, which takes every value from the pack. Every study accepts `--seeds` and `--workers`; S-1 is
deterministic and ignores them. A study scores the gates of the pack's `gates.yaml` whose `study` names it.

S-8 compares the latest finished runs of two or more packs at one corner, each against its own gates. Give each
pack's runs folder with `--runs-root`, one per pack in the same order, or none to look under `--results-root`:

```sh
.venv/bin/python -m studies.s8_compare --pack-dir tests/packs/demo-mesh-6 --pack-dir tests/packs/demo-mesh-16 \
  --results-root /tmp/qtwin-results
```

A study that cannot run ends without a traceback, with the reason on standard error:

| Exit code | Meaning |
|---|---|
| 0 | every run was written |
| 2 | the command line was refused |
| 3 | the adapter cannot run here (a plug-in that is not installed) |
| 4 | the pack does not load; each load error is listed with its file, line and rule |
| 5 | the pack has no value for a key the study needs |
| 6 | the study is not available yet |

## Settings

The engine reads its settings from the environment and nowhere else. It reports every problem at once when it
starts. In production (`QTWIN_ENV=production`) it refuses to start with the values of `.env.example`.

| Variable | Default | Meaning |
|---|---|---|
| `QTWIN_ENV` | `development`; `production` in `compose.yaml` | `development` or `production`. Production refuses unsafe values and turns the API documentation pages off. The compose file defaults to `production`, so a server that leaves it out is not run as development; `.env.example` sets `development` |
| `QTWIN_ENGINE_DATABASE_URL` | none | The engine's PostgreSQL (`postgresql+psycopg://…`); its tables live in schema `engine`. The compose file builds it from the `POSTGRES_*` values below |
| `QTWIN_ENGINE_TOKEN` | none | The service token every call must carry. In production a random value of at least 32 characters |
| `QTWIN_ENGINE_TOKEN_NEXT` | empty | A second token, accepted as well while the token is being changed (below). At least 32 characters in production |
| `QTWIN_DATA` | `data` in development | The data folder: job packs and results. In production it must be set and must exist. In the image it is `/data`, a volume |
| `QTWIN_SOURCES_FILE` | empty | The registry file of data sources, kept outside the repository. Empty: no sources |
| `QTWIN_HOST_MODE` | `public` | `public` or `private`. A public host refuses restricted sources |
| `QTWIN_WORKER_SLOTS` | `1` | Runs at once: the worker's slots, one job each |
| `QTWIN_WORKER_CORES` | `1` | Cores per run: a study is started with `--workers` set to it |
| `QTWIN_WORKER_HEARTBEAT_S` | `10` | Seconds between a worker's heartbeats |
| `QTWIN_WORKER_LOST_S` | `60` | Seconds without a heartbeat after which a worker counts as lost; at least twice the heartbeat. `GET /v1/health` counts only the workers heard from within it |
| `QTWIN_API_PROCESSES` | `1` | The API's processes in the image: `python -m engine.serve` starts that many, after the migration has run once. Each answers any request: nothing a request needs is kept in one process |
| `QTWIN_MAX_SEEDS` | `1000` | The engine's ceiling on a job's seeds; more is a 400. Web's plans stay below it |
| `QTWIN_MAX_RUN_S` | `14400` | The ceiling on a job's `limits.run_max_s`, in seconds; more is a 400 |
| `QTWIN_MAX_JOBS` | `20` | The jobs one workspace may have waiting or running; one more is a 409 |
| `QTWIN_MAX_MODES` | `32` | The most modes a job's pack may have; more is a 400. A non-empty `options` is a 400 too, until the contract names an option |
| `QTWIN_SANDBOX` | `on` | `on` or `off`. `on`: the worker starts each study in the kernel's Landlock sandbox (`engine/sandbox.py`): the study writes only its job's folder and its own study's results folder, reads only those, its project's results and the code it runs, and opens no TCP connection. In production the worker does not start on a kernel without Landlock ABI 4 (Linux 6.7 or later), and says why; in development it warns once and runs the study with what the kernel has. `off` is for development only, with one warning; production refuses it |
| `QTWIN_HOST_FACTOR` | `1.0` | How much slower than the reference machine this server runs a study. `validate`'s answer gives each study an `estimate` (seconds for one corner = `fixed_s + per_seed_s × seeds`) from constants measured on a reference laptop with one core per run (`studies/registry.py`, `ESTIMATES`); both numbers are multiplied by this factor, and the per-seed part is shared by `QTWIN_WORKER_CORES`. To find it: a real run's time on this server divided by its estimate at factor 1.0 (`fixed_s + per_seed_s × seeds`), over a few runs of the long studies; the engine's log line `estimate_off` names a job whose time is more than twice or less than half its estimate. A number above 0 |
| `QTWIN_GIT_COMMIT` | `unknown` | The commit the code was built from, reported by `GET /v1/health`. The image takes it as a build argument |
| `SENTRY_DSN` | empty | Error reports. Empty means off; with a value, install the `sentry` extra. In `compose.yaml` the worker is on a network with no route out, so the worker's reports cannot leave: only `engine-api`'s do |
| `SENTRY_ENVIRONMENT` | the value of `QTWIN_ENV` | The environment name on error reports |

For the compose file only:

| Variable | Meaning |
|---|---|
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | The database service's user, password and database. Letters and digits only in the password: it is written into a URL as it is |
| `QTWIN_VERSION` | Build argument: the version recorded in the image, checked against the package's own |
| `QTWIN_WORKER_CPUS`, `QTWIN_WORKER_MEMORY` | The CPU and memory caps of the `engine-worker` container (default `1` and `2g`). Set the CPUs to slots × cores, and leave the rest of the machine to web and PostgreSQL |
| `QTWIN_DB_USER`, `QTWIN_DB_PASSWORD` | The engine's own database role (default user `qtwin_engine`; the password has no default). The postgres container makes it, and schema `engine` owned by it, the first time its data folder is created; `engine-api` and `engine-worker` connect as it, never as the `POSTGRES_USER` superuser. A database volume made before keeps what it has: start it again empty, or make the role by hand |
| `QTWIN_EXAMPLES_DIR` | The folder of example packs, mounted read-only at `/examples` in `engine-api`. Required, with no default; `.env.example` names `./fixtures/engine/examples`, the made-up packs of this repository |

The CPU and memory caps of the worker container belong in the compose file, not in the engine's settings.

The compose file puts `postgres` and `engine-worker` on the network `engine` only, which is `internal`: it has no
route out, so the worker, and every study it starts, reaches the database and nothing else (Landlock does not stop
UDP; this does). `engine-api` is on that network and on the default one, where a server's override publishes its
port. An override must not add `engine-worker` or `postgres` to another network.

### Changing the token

Both tokens are accepted at once, so the token can be changed without downtime:

1. Set the new token as `QTWIN_ENGINE_TOKEN_NEXT` on the engine and restart it: the old and the new token both work.
2. Switch the website (every client) to the new token.
3. Make the new token `QTWIN_ENGINE_TOKEN`, empty `QTWIN_ENGINE_TOKEN_NEXT` and restart: the old token is refused.

## Make targets

| Target | What it does |
|---|---|
| `make install` | Create `.venv` and install the engine with its development tools |
| `make dev` | Run the engine on `http://127.0.0.1:8001` with the settings of `.env` |
| `make worker` | Run the worker with the settings of `.env`: it runs the queued jobs until Ctrl-C |
| `make migrate` | Bring the engine's database to the latest migration |
| `make db` | Start a throwaway PostgreSQL for the tests on `127.0.0.1:5433` |
| `make db-stop` | Stop it; the container is removed |
| `make test` | The tests. The database tests need `make db` (or `QTWIN_TEST_DATABASE_URL`) |
| `make lint` | `ruff` |
| `make imports` | The import rules of `pyproject.toml`: the physics and the studies never import the service |
| `make nodata` | The no-data check: no server address, e-mail address, database host or internal name in a tracked file |
| `make check` | All four: lint, import rules, no-data check, tests |
| `make lock` | Write `constraints/engine.txt`, the image's dependencies with their hashes (`uv`, reads PyPI) |
| `make image` | Build the image `q-twin-engine:<version>` from the working tree, with the commit and the version from git |
| `make test-image` | Start the image built by `make image` from a folder that holds only `compose.yaml` and a settings file, as on a server, and check it (Docker; about a minute) |

## What is not included

This repository holds code only: no real pack, no result and no secret.

- **A closed calibration method.** The engine runs with ideal calibration and the published methods. A closed
  method is a separate plug-in, found through the entry point `qtwin.calibration`, and is not part of this
  repository.
- **Foundry kits under NDA.** A process design kit under a non-disclosure agreement is never in this repository.
  Kit adapters are plug-ins; packs carry their own values.

## Licence

The Functional Source License, version 1.1, with Apache 2.0 as the future licence (FSL-1.1-ALv2).
Each release becomes available under the Apache License 2.0 two years after it is published.
The full text is in [LICENSE](LICENSE). Copyright 2026 Q-Memory Ltd.

Contributions: see [CONTRIBUTING.md](CONTRIBUTING.md). Security problems: see [SECURITY.md](SECURITY.md).
