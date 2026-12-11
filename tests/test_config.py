"""Settings come from the environment only, and production refuses unsafe values."""
import dataclasses
from pathlib import Path

import pytest

from engine.config import ConfigError, load_settings

REPO = Path(__file__).resolve().parent.parent
DEV = {
    "QTWIN_ENGINE_DATABASE_URL": "postgresql+psycopg://qtwin:qtwin@localhost:5432/qtwin",
    "QTWIN_ENGINE_TOKEN": "dev-only-token",
}
LONG = "t" * 32
NEXT = "n" * 32


def production(tmp_path, **changes):
    env = {**DEV, "QTWIN_ENV": "production", "QTWIN_ENGINE_TOKEN": LONG, "QTWIN_DATA": str(tmp_path)}
    env.update(changes)
    return {k: v for k, v in env.items() if v is not None}


def problems(env) -> str:
    with pytest.raises(ConfigError) as caught:
        load_settings(env)
    return str(caught.value)


def read_env_file(path: Path) -> dict[str, str]:
    pairs = (line.split("=", 1) for line in path.read_text().splitlines() if "=" in line and not line.startswith("#"))
    return {name.strip(): value.strip() for name, value in pairs}


def test_development_needs_only_a_database_url_and_a_token():
    s = load_settings(DEV)
    assert s.env == "development" and not s.production
    assert s.database_url == DEV["QTWIN_ENGINE_DATABASE_URL"]
    assert s.token == "dev-only-token" and s.token_next is None
    assert s.data == Path("data") and s.sources_file is None
    assert s.host_mode == "public"
    assert (s.worker_slots, s.worker_cores, s.worker_heartbeat_s, s.worker_lost_s) == (1, 1, 10, 60)
    assert s.api_processes == 1
    assert s.sentry_dsn == ""


def test_only_the_given_environment_is_read(monkeypatch):
    monkeypatch.setenv("QTWIN_ENGINE_TOKEN", "from-the-process")
    assert load_settings(DEV).token == "dev-only-token"


def test_the_process_environment_is_read_when_none_is_given(monkeypatch):
    for name, value in DEV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("QTWIN_WORKER_SLOTS", "3")
    assert load_settings().worker_slots == 3


def test_no_default_names_a_database():
    assert "QTWIN_ENGINE_DATABASE_URL" in problems({"QTWIN_ENGINE_TOKEN": "dev-only-token"})


def test_no_default_token():
    assert "QTWIN_ENGINE_TOKEN" in problems({"QTWIN_ENGINE_DATABASE_URL": DEV["QTWIN_ENGINE_DATABASE_URL"]})


def test_settings_cannot_be_changed():
    s = load_settings(DEV)
    with pytest.raises(dataclasses.FrozenInstanceError):
        s.token = "other"


def test_secrets_are_not_in_the_printed_form():
    s = load_settings({**DEV, "QTWIN_ENGINE_TOKEN_NEXT": "the-next-token", "SENTRY_DSN": "https://key@errors.example/1"})
    shown = repr(s)
    assert "dev-only-token" not in shown and "the-next-token" not in shown
    assert "qtwin:qtwin" not in shown and "key@errors" not in shown


def test_every_problem_is_listed_at_once():
    text = problems({"QTWIN_ENV": "staging", "QTWIN_WORKER_SLOTS": "many", "QTWIN_HOST_MODE": "open"})
    for name in ("QTWIN_ENV", "QTWIN_WORKER_SLOTS", "QTWIN_HOST_MODE", "QTWIN_ENGINE_DATABASE_URL", "QTWIN_ENGINE_TOKEN"):
        assert name in text


@pytest.mark.parametrize("name", ["QTWIN_WORKER_SLOTS", "QTWIN_WORKER_CORES", "QTWIN_WORKER_HEARTBEAT_S",
                                  "QTWIN_WORKER_LOST_S", "QTWIN_API_PROCESSES"])
def test_worker_numbers_are_at_least_one(name):
    assert name in problems({**DEV, name: "0"})


def test_a_worker_is_lost_only_after_missing_at_least_one_heartbeat():
    assert load_settings({**DEV, "QTWIN_WORKER_HEARTBEAT_S": "30", "QTWIN_WORKER_LOST_S": "60"}).worker_lost_s == 60
    text = problems({**DEV, "QTWIN_WORKER_HEARTBEAT_S": "30", "QTWIN_WORKER_LOST_S": "59"})
    assert "QTWIN_WORKER_LOST_S" in text and "QTWIN_WORKER_HEARTBEAT_S" in text


def test_production_starts_with_safe_values(tmp_path):
    s = load_settings(production(tmp_path, QTWIN_ENGINE_TOKEN_NEXT=NEXT, QTWIN_HOST_MODE="private"))
    assert s.production and s.data == tmp_path
    assert s.token == LONG and s.token_next == NEXT and s.host_mode == "private"


def test_production_refuses_a_missing_database_url(tmp_path):
    assert "QTWIN_ENGINE_DATABASE_URL" in problems(production(tmp_path, QTWIN_ENGINE_DATABASE_URL=None))


def test_production_refuses_a_missing_data_folder_setting(tmp_path):
    assert "QTWIN_DATA" in problems(production(tmp_path, QTWIN_DATA=None))


def test_production_refuses_a_data_folder_that_does_not_exist(tmp_path):
    assert "QTWIN_DATA" in problems(production(tmp_path, QTWIN_DATA=str(tmp_path / "not-mounted")))


def test_production_refuses_a_missing_token(tmp_path):
    assert "QTWIN_ENGINE_TOKEN" in problems(production(tmp_path, QTWIN_ENGINE_TOKEN=None))


def test_production_refuses_a_token_under_32_characters(tmp_path):
    text = problems(production(tmp_path, QTWIN_ENGINE_TOKEN="s" * 31))
    assert "QTWIN_ENGINE_TOKEN" in text and "32" in text


def test_production_refuses_a_next_token_under_32_characters(tmp_path):
    assert "QTWIN_ENGINE_TOKEN_NEXT" in problems(production(tmp_path, QTWIN_ENGINE_TOKEN_NEXT="s" * 31))


def test_a_refused_token_is_not_printed(tmp_path):
    assert "short-secret" not in problems(production(tmp_path, QTWIN_ENGINE_TOKEN="short-secret"))


def test_the_example_file_loads_in_development():
    s = load_settings(read_env_file(REPO / ".env.example"))
    assert s.env == "development"


def test_the_example_file_is_refused_in_production(tmp_path, monkeypatch):
    """In an empty folder, so a `./data` made by `scripts/dev.sh` in the repository does not hide the problem."""
    monkeypatch.chdir(tmp_path)
    text = problems({**read_env_file(REPO / ".env.example"), "QTWIN_ENV": "production"})
    assert "QTWIN_ENGINE_TOKEN" in text and "QTWIN_DATA" in text


def test_the_example_file_says_what_production_refuses_and_what_it_does_not_check(tmp_path):
    """F16: production refuses the example's token and a missing data folder, nothing else of it (the database URL
    and the Postgres password pass), so the file must not say that every value is refused."""
    example = read_env_file(REPO / ".env.example")
    s = load_settings({**example, "QTWIN_ENV": "production", "QTWIN_ENGINE_TOKEN": "s" * 32, "QTWIN_DATA": str(tmp_path)})
    assert s.database_url == example["QTWIN_ENGINE_DATABASE_URL"]
    header = (REPO / ".env.example").read_text().split("\n\n", 1)[0]
    assert "refuses to start with them" not in header
    assert "QTWIN_ENGINE_TOKEN" in header and "QTWIN_DATA" in header and "does not check" in header


def test_the_database_must_be_postgresql():
    assert "QTWIN_ENGINE_DATABASE_URL" in problems({**DEV, "QTWIN_ENGINE_DATABASE_URL": "sqlite:///engine.db"})


def test_the_commit_comes_from_the_build():
    assert load_settings({**DEV, "QTWIN_GIT_COMMIT": "abc1234"}).git_commit == "abc1234"
    assert load_settings(DEV).git_commit == "unknown"


def test_the_worker_starts_without_the_service_token(tmp_path):
    """The worker answers no request, so its container is not given the token web sends (J-04)."""
    assert load_settings({"QTWIN_ENGINE_DATABASE_URL": DEV["QTWIN_ENGINE_DATABASE_URL"]}, token=False).token == ""
    assert load_settings(production(tmp_path, QTWIN_ENGINE_TOKEN=None), token=False).production
    assert "QTWIN_ENGINE_TOKEN" in problems(production(tmp_path, QTWIN_ENGINE_TOKEN="short"))
    with pytest.raises(ConfigError, match="QTWIN_ENGINE_TOKEN"):
        load_settings(production(tmp_path, QTWIN_ENGINE_TOKEN="short"), token=False)


def test_the_api_runs_the_number_of_processes_it_is_given():
    assert load_settings({**DEV, "QTWIN_API_PROCESSES": "2"}).api_processes == 2
    assert "QTWIN_API_PROCESSES" in problems({**DEV, "QTWIN_API_PROCESSES": "two"})


# ----- G-06: the sandbox around each study


def test_studies_run_in_the_sandbox_unless_development_switches_it_off(tmp_path):
    assert load_settings(DEV).sandbox == "on"
    assert load_settings({**DEV, "QTWIN_SANDBOX": "off"}).sandbox == "off"
    assert load_settings(production(tmp_path)).sandbox == "on"
    assert load_settings(production(tmp_path, QTWIN_SANDBOX="ON")).sandbox == "on"


def test_production_refuses_the_sandbox_off(tmp_path):
    text = problems(production(tmp_path, QTWIN_SANDBOX="off"))
    assert "QTWIN_SANDBOX" in text and "development" in text


def test_the_sandbox_setting_is_on_or_off():
    assert "QTWIN_SANDBOX" in problems({**DEV, "QTWIN_SANDBOX": "maybe"})


def test_the_example_file_keeps_the_sandbox_on():
    assert read_env_file(REPO / ".env.example")["QTWIN_SANDBOX"] == "on"
