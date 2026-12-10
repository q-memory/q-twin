# q-twin engine: local commands. Python 3.12+ and uv.
# The no-data check reads the private list of internal names from this file when it exists (it is git-ignored).
export QTWIN_NODATA_TERMS ?= md/platform/nodata_terms.txt
.PHONY: install test lint imports nodata check

install:      ## create .venv and install the engine with its development tools
	uv venv -q --allow-existing --python 3.12 .venv && uv pip install -q --python .venv/bin/python -e ".[engine,dev]"

test:
	.venv/bin/pytest -q

lint:
	.venv/bin/ruff check engine qmemory_sim studies tests scripts

imports:      ## the import rules of pyproject.toml
	.venv/bin/lint-imports

nodata:       ## the no-data check: no server address, e-mail address, real database host or internal name
	.venv/bin/python scripts/check_no_data.py

check: lint imports nodata test
