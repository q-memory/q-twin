"""Log lines are JSON, and error reports are off unless a DSN is set."""
import io
import json
import sys
import types

import pytest
import structlog

from engine.config import ConfigError, load_settings
from engine.log import configure_logging, init_error_reports

DEV = {
    "QTWIN_ENGINE_DATABASE_URL": "postgresql+psycopg://qtwin:qtwin@localhost:5432/qtwin",
    "QTWIN_ENGINE_TOKEN": "dev-only-token",
}


def test_a_log_line_is_one_json_object():
    out = io.StringIO()
    configure_logging(stream=out)
    structlog.get_logger().info("job.claimed", job_id="j-1", tenant="t-1")
    line = json.loads(out.getvalue())
    assert line["event"] == "job.claimed" and line["job_id"] == "j-1" and line["tenant"] == "t-1"
    assert line["level"] == "info" and line["timestamp"].endswith("Z")


def test_values_bound_for_a_request_are_on_every_line():
    out = io.StringIO()
    configure_logging(stream=out)
    structlog.contextvars.bind_contextvars(request_id="r-9")
    try:
        structlog.get_logger().info("first")
        structlog.get_logger().warning("second")
    finally:
        structlog.contextvars.clear_contextvars()
    assert [json.loads(line)["request_id"] for line in out.getvalue().splitlines()] == ["r-9", "r-9"]


def test_error_reports_are_off_without_a_dsn(monkeypatch):
    monkeypatch.delitem(sys.modules, "sentry_sdk", raising=False)
    assert init_error_reports(load_settings(DEV)) is False
    assert "sentry_sdk" not in sys.modules


def test_error_reports_never_send_personal_data(monkeypatch):
    calls = []
    fake = types.ModuleType("sentry_sdk")
    fake.init = lambda **kwargs: calls.append(kwargs)
    monkeypatch.setitem(sys.modules, "sentry_sdk", fake)
    settings = load_settings({**DEV, "SENTRY_DSN": "https://key@errors.example/1", "SENTRY_ENVIRONMENT": "staging"})
    assert init_error_reports(settings) is True
    assert calls == [{"dsn": "https://key@errors.example/1", "environment": "staging", "send_default_pii": False,
                      "include_local_variables": False, "max_request_body_size": "never"}]


def test_a_dsn_without_the_extra_installed_is_a_clear_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "sentry_sdk", None)  # makes `import sentry_sdk` fail
    with pytest.raises(ConfigError, match="sentry"):
        init_error_reports(load_settings({**DEV, "SENTRY_DSN": "https://key@errors.example/1"}))
