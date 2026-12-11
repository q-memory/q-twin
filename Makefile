# q-twin engine: local commands. Python 3.12+ and uv.
# The no-data check reads the private list of internal names from this file when it exists (it is git-ignored).
export QTWIN_NODATA_TERMS ?= md/platform/nodata_terms.txt
# The database tests use this PostgreSQL; `make db` starts it in a throwaway container.
export QTWIN_TEST_DATABASE_URL ?= postgresql+psycopg://qtwin:qtwin@localhost:5433/qtwin
.PHONY: install dev worker migrate db db-stop test lint imports nodata check lock image test-image

install:      ## create .venv and install the engine with its development tools
	uv venv -q --allow-existing --python 3.12 .venv && uv pip install -q --python .venv/bin/python -e ".[engine,dev]"

dev:          ## run the engine on http://127.0.0.1:8001 with the settings of .env
	$(if $(wildcard .env),set -a && . ./.env && set +a &&,) .venv/bin/uvicorn engine.app:create_app --factory --reload --host 127.0.0.1 --port 8001

worker:       ## run the worker with the settings of .env: it runs the queued jobs until Ctrl-C
	$(if $(wildcard .env),set -a && . ./.env && set +a &&,) .venv/bin/python -m engine.worker

migrate:      ## bring the engine's database to the latest migration (QTWIN_ENGINE_DATABASE_URL, from .env if present)
	$(if $(wildcard .env),set -a && . ./.env && set +a &&,) .venv/bin/alembic upgrade head

db:           ## start a throwaway PostgreSQL for the tests on 127.0.0.1:5433 (make db-stop removes it)
	docker run -d --rm --name qtwin-test-db -e POSTGRES_USER=qtwin -e POSTGRES_PASSWORD=qtwin -e POSTGRES_DB=qtwin \
		-p 127.0.0.1:5433:5432 postgres:16

db-stop:
	docker stop qtwin-test-db

test:         ## needs the test database: make db
	.venv/bin/pytest -q

lint:
	.venv/bin/ruff check engine qmemory_sim studies theme tests scripts migrations

imports:      ## the import rules of pyproject.toml
	.venv/bin/lint-imports

nodata:       ## the no-data check: no server address, e-mail address, real database host or internal name
	.venv/bin/python scripts/check_no_data.py

check: lint imports nodata test

# The image's dependencies, pinned with their hashes (constraints/engine.txt): the `engine` and `sentry` extras of
# pyproject.toml and the build backend (constraints/build.in), resolved for Python 3.12 on Linux, as in the image.
# The pins already there are kept while they still fit; `make lock LOCK_FLAGS=--upgrade` takes the newest versions.
LOCK_FLAGS ?=
lock:         ## pin the image's dependencies with their hashes in constraints/engine.txt (uv; reads PyPI)
	uv pip compile pyproject.toml constraints/build.in --extra engine --extra sentry --generate-hashes \
		--python-version 3.12 --python-platform linux --annotation-style line $(LOCK_FLAGS) \
		--custom-compile-command "make lock" -o constraints/engine.txt

# `make image`: the commit and the version come from git. At a release tag `v<version>` the version is the tag's;
# elsewhere it is the package's own. A working tree with changes is built as it is, its commit marked `-dirty`.
IMAGE_COMMIT ?= $(shell git rev-parse --short=12 HEAD)$(if $(shell git status --porcelain),-dirty,)
IMAGE_VERSION ?= $(or $(shell git describe --tags --exact-match --match 'v[0-9]*' HEAD 2>/dev/null | sed 's/^v//'),$(shell sed -n 's/^__version__ = "\(.*\)"$$/\1/p' engine/__init__.py))

image:        ## build the engine image q-twin-engine:<version> from the working tree, commit and version from git
	docker build --build-arg QTWIN_GIT_COMMIT=$(IMAGE_COMMIT) --build-arg QTWIN_VERSION=$(IMAGE_VERSION) \
		-t q-twin-engine:$(IMAGE_VERSION) .

test-image:   ## start the image of `make image` from a folder with only compose.yaml and a settings file (Docker)
	QTWIN_IMAGE_TESTS=1 .venv/bin/pytest -q tests/test_image_compose.py
