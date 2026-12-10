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

The build stops when `QTWIN_VERSION` is not the package's own version. The image runs as a user without root
rights. The worker service (`engine-worker`, the same image with another command) is a commented placeholder in
`compose.yaml` until the worker exists.

### Without Docker

Python 3.12 or later and `uv`:

```sh
make install          # .venv with the engine and its development tools
make db               # a throwaway PostgreSQL for the tests, on 127.0.0.1:5433
make check            # lint, import rules, no-data check, tests
cp .env.example .env  # then point QTWIN_ENGINE_DATABASE_URL at a PostgreSQL you run
make migrate && make dev
```

`make dev` serves on `http://127.0.0.1:8001`, with the API documentation at `/docs` in development.

## Running a study from the command line

> **Not yet.** The physics and the studies arrive in the next phase of work, with small made-up example packs.
> This section will then say how to run a study on one of them without the service.

## Settings

The engine reads its settings from the environment and nowhere else. It reports every problem at once when it
starts. In production (`QTWIN_ENV=production`) it refuses to start with the values of `.env.example`.

| Variable | Default | Meaning |
|---|---|---|
| `QTWIN_ENV` | `development` | `development` or `production`. Production refuses unsafe values and turns the API documentation pages off |
| `QTWIN_ENGINE_DATABASE_URL` | none | The engine's PostgreSQL (`postgresql+psycopg://…`); its tables live in schema `engine`. The compose file builds it from the `POSTGRES_*` values below |
| `QTWIN_ENGINE_TOKEN` | none | The service token every call must carry. In production a random value of at least 32 characters |
| `QTWIN_ENGINE_TOKEN_NEXT` | empty | A second token, accepted as well while the token is being changed (below). At least 32 characters in production |
| `QTWIN_DATA` | `data` in development | The data folder: job packs and results. In production it must be set and must exist. In the image it is `/data`, a volume |
| `QTWIN_SOURCES_FILE` | empty | The registry file of data sources, kept outside the repository. Empty: no sources |
| `QTWIN_HOST_MODE` | `public` | `public` or `private`. A public host refuses restricted sources |
| `QTWIN_WORKER_SLOTS` | `1` | Runs at once |
| `QTWIN_WORKER_CORES` | `1` | Cores per run |
| `QTWIN_WORKER_HEARTBEAT_S` | `10` | Seconds between a worker's heartbeats |
| `QTWIN_WORKER_LOST_S` | `60` | Seconds without a heartbeat after which a worker counts as lost; at least twice the heartbeat. `GET /v1/health` counts only the workers heard from within it |
| `QTWIN_GIT_COMMIT` | `unknown` | The commit the code was built from, reported by `GET /v1/health`. The image takes it as a build argument |
| `SENTRY_DSN` | empty | Error reports. Empty means off; with a value, install the `sentry` extra |
| `SENTRY_ENVIRONMENT` | the value of `QTWIN_ENV` | The environment name on error reports |

For the compose file only:

| Variable | Meaning |
|---|---|
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | The database service's user, password and database. Letters and digits only in the password: it is written into a URL as it is |
| `QTWIN_VERSION` | Build argument: the version recorded in the image, checked against the package's own |

The CPU and memory caps of the worker container belong in the compose file, not in these settings.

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
| `make migrate` | Bring the engine's database to the latest migration |
| `make db` | Start a throwaway PostgreSQL for the tests on `127.0.0.1:5433` |
| `make db-stop` | Stop it; the container is removed |
| `make test` | The tests. The database tests need `make db` (or `QTWIN_TEST_DATABASE_URL`) |
| `make lint` | `ruff` |
| `make imports` | The import rules of `pyproject.toml`: the physics and the studies never import the service |
| `make nodata` | The no-data check: no server address, e-mail address, database host or internal name in a tracked file |
| `make check` | All four: lint, import rules, no-data check, tests |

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
