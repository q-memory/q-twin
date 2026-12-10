"""Logging for every role of the engine: one JSON object per line.

An event names ids (tenant, project, job, run, request), never a person. Error reports are a switch:
with SENTRY_DSN empty, `sentry_sdk` is not even imported.
"""
from __future__ import annotations

import sys
from typing import TextIO

import structlog

from engine.config import ConfigError, Settings


def configure_logging(stream: TextIO | None = None) -> None:
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.JSONRenderer(),
        ],
        logger_factory=structlog.PrintLoggerFactory(file=stream or sys.stdout),
        cache_logger_on_first_use=False,
    )


def init_error_reports(settings: Settings) -> bool:
    """Switch error reports on when a DSN is set. Returns whether they are on."""
    if not settings.sentry_dsn:
        return False
    try:
        import sentry_sdk
    except ImportError as missing:
        raise ConfigError("SENTRY_DSN is set but sentry-sdk is not installed: install the `sentry` extra") from missing
    # No frame's local values (the ASGI scope among them holds the raw Authorization header) and no request body
    # (a user's pack texts) are sent: an error report carries the stack and the message only (W-06).
    sentry_sdk.init(dsn=settings.sentry_dsn, environment=settings.sentry_environment, send_default_pii=False,
                    include_local_variables=False, max_request_body_size="never")
    return True
