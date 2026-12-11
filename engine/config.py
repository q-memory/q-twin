"""Settings of the engine, read from the environment and nowhere else.

Every private value is a setting: the database, the service token, the data folder. The repository holds
`.env.example` with development values only. `load_settings` collects every problem and reports them
together, and in production it refuses values that are unsafe.
"""
from __future__ import annotations

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

ENVIRONMENTS = ("development", "production")
HOST_MODES = ("public", "private")
SANDBOX = ("on", "off")
TOKEN_MIN = 32


class ConfigError(Exception):
    """One or more settings are missing or unsafe. The message lists them all."""


@dataclass(frozen=True)
class Settings:
    env: str
    database_url: str = field(repr=False)
    token: str = field(repr=False)
    token_next: str | None = field(repr=False)
    data: Path
    sources_file: Path | None
    host_mode: str
    worker_slots: int
    worker_cores: int
    worker_heartbeat_s: int
    worker_lost_s: int
    api_processes: int
    max_seeds: int
    max_run_s: int
    max_jobs: int
    max_modes: int
    sandbox: str
    host_factor: float
    sentry_dsn: str = field(repr=False)
    sentry_environment: str
    git_commit: str

    @property
    def production(self) -> bool:
        return self.env == "production"


def load_settings(environ: Mapping[str, str] | None = None, *, token: bool = True) -> Settings:
    """The settings from `environ` (the process's environment when None). `token=False` is for the worker, which
    answers no request: the service token may then be missing, but a token that is set must still be safe."""
    e = os.environ if environ is None else environ
    errors: list[str] = []

    def get(name: str, default: str = "") -> str:
        return e.get(name, default).strip()

    def choice(name: str, default: str, allowed: tuple[str, ...]) -> str:
        value = get(name, default).lower()
        if value not in allowed:
            errors.append(f"{name} must be one of {', '.join(allowed)}, not {value!r}")
        return value

    def at_least_one(name: str, default: str) -> int:
        value = get(name, default)
        try:
            number = int(value)
        except ValueError:
            number = 0
        if number < 1:
            errors.append(f"{name} must be a whole number of at least 1, not {value!r}")
        return number

    def positive(name: str, default: str) -> float:
        value = get(name, default)
        try:
            number = float(value)
        except ValueError:
            number = 0.0
        if not (math.isfinite(number) and number > 0):
            errors.append(f"{name} must be a number above 0, not {value!r}")
        return number

    env = choice("QTWIN_ENV", "development", ENVIRONMENTS)
    production = env == "production"
    data = get("QTWIN_DATA") if production else get("QTWIN_DATA", "data")
    s = Settings(
        env=env,
        database_url=get("QTWIN_ENGINE_DATABASE_URL"),
        token=get("QTWIN_ENGINE_TOKEN"),
        token_next=get("QTWIN_ENGINE_TOKEN_NEXT") or None,
        data=Path(data),
        sources_file=Path(get("QTWIN_SOURCES_FILE")) if get("QTWIN_SOURCES_FILE") else None,
        host_mode=choice("QTWIN_HOST_MODE", "public", HOST_MODES),
        worker_slots=at_least_one("QTWIN_WORKER_SLOTS", "1"),
        worker_cores=at_least_one("QTWIN_WORKER_CORES", "1"),
        worker_heartbeat_s=at_least_one("QTWIN_WORKER_HEARTBEAT_S", "10"),
        worker_lost_s=at_least_one("QTWIN_WORKER_LOST_S", "60"),  # silent this long: the worker is lost
        api_processes=at_least_one("QTWIN_API_PROCESSES", "1"),  # engine-api's processes (engine.serve)
        # The engine's own ceilings on a job (G-09): above every plan web sells, below what the server can give.
        max_seeds=at_least_one("QTWIN_MAX_SEEDS", "1000"),
        max_run_s=at_least_one("QTWIN_MAX_RUN_S", "14400"),
        max_jobs=at_least_one("QTWIN_MAX_JOBS", "20"),      # queued and running jobs of one workspace
        max_modes=at_least_one("QTWIN_MAX_MODES", "32"),    # the modes of the pack a job runs
        # Each study in the kernel's Landlock sandbox (G-06, engine.sandbox); `off` in development only.
        sandbox=choice("QTWIN_SANDBOX", "on", SANDBOX),
        # How much slower than the reference machine this server runs a study (BUG-B01): scales the estimates.
        host_factor=positive("QTWIN_HOST_FACTOR", "1.0"),
        sentry_dsn=get("SENTRY_DSN"),
        sentry_environment=get("SENTRY_ENVIRONMENT") or env,
        git_commit=get("QTWIN_GIT_COMMIT") or "unknown",  # written into the image when it is built
    )

    if not s.database_url:
        errors.append("QTWIN_ENGINE_DATABASE_URL must be set: the engine has no default database")
    elif not s.database_url.startswith("postgresql"):
        errors.append("QTWIN_ENGINE_DATABASE_URL must be a PostgreSQL URL (postgresql+psycopg://...)")
    if token and not s.token:
        errors.append("QTWIN_ENGINE_TOKEN must be set: the service token web sends with every request")
    if s.worker_heartbeat_s >= 1 and 1 <= s.worker_lost_s < 2 * s.worker_heartbeat_s:
        errors.append(f"QTWIN_WORKER_LOST_S ({s.worker_lost_s}) must be at least twice QTWIN_WORKER_HEARTBEAT_S "
                      f"({s.worker_heartbeat_s}), so a worker that misses one heartbeat is not lost")

    if production:
        if s.sandbox == "off":
            errors.append("QTWIN_SANDBOX=off is for development only: in production every study runs in the sandbox")
        if s.token and len(s.token) < TOKEN_MIN:
            errors.append(f"QTWIN_ENGINE_TOKEN must be a random value of at least {TOKEN_MIN} characters in production")
        if s.token_next and len(s.token_next) < TOKEN_MIN:
            errors.append(f"QTWIN_ENGINE_TOKEN_NEXT must be at least {TOKEN_MIN} characters in production")
        if not data:
            errors.append("QTWIN_DATA must be set in production: the folder that holds the results")
        elif not s.data.is_dir():
            errors.append(f"QTWIN_DATA names a folder that does not exist: {s.data}")

    if errors:
        raise ConfigError("configuration problems:\n- " + "\n- ".join(errors))
    return s
