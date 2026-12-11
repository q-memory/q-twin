"""Serve the API: `python -m engine.serve [--host H] [--port P]`, the image's command after the migration.

The settings are checked first, so a server with unsafe values stops here with the list of problems, and
uvicorn starts `QTWIN_API_PROCESSES` processes. Several processes are safe: every request reads and writes the
database, and no process keeps anything another one needs (idempotency keys, the queue and the workers are rows).
"""
from __future__ import annotations

import argparse
import sys

from engine.config import ConfigError, load_settings


def uvicorn_options(argv: list[str] | None = None) -> dict:
    parser = argparse.ArgumentParser(prog="python -m engine.serve", description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="0.0.0.0", help="the address to listen on (default 0.0.0.0, the image's)")
    parser.add_argument("--port", type=int, default=8000, help="the port to listen on (default 8000)")
    args = parser.parse_args(argv)
    try:
        settings = load_settings()
    except ConfigError as error:
        raise SystemExit(str(error)) from None
    return {"app": "engine.app:create_app", "factory": True, "host": args.host, "port": args.port,
            "workers": settings.api_processes}


def main(argv: list[str] | None = None) -> None:
    import uvicorn

    uvicorn.run(**uvicorn_options(sys.argv[1:] if argv is None else argv))


if __name__ == "__main__":
    main()
