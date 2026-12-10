# q-twin engine: local commands. Python 3.12+ and uv.
# The no-data check reads the private list of internal names from this file when it exists (it is git-ignored).
export QTWIN_NODATA_TERMS ?= md/platform/nodata_terms.txt
# The database tests use this PostgreSQL; `make db` starts it in a throwaway container.
export QTWIN_TEST_DATABASE_URL ?= postgresql+psycopg://qtwin:qtwin@localhost:5433/qtwin
.PHONY: install dev migrate db db-stop test lint imports nodata check

install:      ## create .venv and install the engine with its development tools
	uv venv -q --allow-existing --python 3.12 .venv && uv pip install -q --python .venv/bin/python -e ".[engine,dev]"

dev:          ## run the engine on http://127.0.0.1:8001 with the settings of .env
	.venv/bin/uvicorn engine.app:create_app --factory --reload --host 127.0.0.1 --port 8001 $(if $(wildcard .env),--env-file .env,)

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
