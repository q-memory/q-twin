"""The reference compose file and the Dockerfile: the engine alone, with no published port and no private value.

Running them is the exit test of T-09 (README, "Running the engine"); these tests read the two files, so that a
change that publishes a port, writes a secret or runs the image as root is caught by `make check`.
"""
import re
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
VARIABLE = re.compile(r"\$\{([A-Z0-9_]+)(?:(:?[-?])([^}]*))?\}")


def read_env_file(path: Path) -> dict[str, str]:
    pairs = (line.split("=", 1) for line in path.read_text().splitlines() if "=" in line and not line.startswith("#"))
    return {name.strip(): value.strip() for name, value in pairs}


@pytest.fixture(scope="module")
def compose():
    return yaml.safe_load((REPO / "compose.yaml").read_text())


@pytest.fixture(scope="module")
def dockerfile():
    return (REPO / "Dockerfile").read_text()


def environment(service: dict) -> dict[str, str]:
    env = service.get("environment", {})
    if isinstance(env, list):
        env = dict(item.split("=", 1) for item in env)
    return {name: str(value) for name, value in env.items()}


def test_the_engine_and_its_database_are_services(compose):
    assert {"engine-api", "postgres"} <= set(compose["services"])


def test_no_service_publishes_a_port_to_the_host(compose):
    for name, service in compose["services"].items():
        assert "ports" not in service, f"{name} publishes a port"
    assert "8000" in [str(port) for port in compose["services"]["engine-api"].get("expose", [])]


def test_every_setting_comes_from_a_variable(compose):
    for name, service in compose["services"].items():
        for key, value in environment(service).items():
            assert VARIABLE.search(value), f"{name}: {key} is written in the file, not read from a variable"


def test_the_build_passes_the_commit_and_the_version(compose):
    build = compose["services"]["engine-api"]["build"]
    assert set(build["args"]) == {"QTWIN_GIT_COMMIT", "QTWIN_VERSION"}
    assert all(VARIABLE.search(str(value)) for value in build["args"].values())


def test_every_required_variable_is_in_the_example_file():
    """`docker compose --env-file .env.example up` must find every variable that has no default."""
    example = read_env_file(REPO / ".env.example")
    text = (REPO / "compose.yaml").read_text()
    required = {name for name, op, _ in VARIABLE.findall(text) if op in ("", ":?", "?")}
    assert required, "compose.yaml reads its values from variables"
    assert required <= set(example), sorted(required - set(example))


def test_the_example_file_holds_the_database_service_settings():
    example = read_env_file(REPO / ".env.example")
    for name in ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB"):
        assert example.get(name), name


def test_no_image_names_a_registry(compose):
    for name, service in compose["services"].items():
        image = service.get("image", "")
        assert "/" not in image.split(":")[0], f"{name}: {image}"


def test_the_api_migrates_before_it_serves(compose, dockerfile):
    command = compose["services"]["engine-api"].get("command") or dockerfile
    command = command if isinstance(command, str) else " ".join(command)
    assert "alembic upgrade head" in command and "uvicorn" in command
    assert command.index("alembic upgrade head") < command.index("uvicorn")


def test_the_api_waits_for_a_healthy_database(compose):
    depends = compose["services"]["engine-api"]["depends_on"]
    assert depends["postgres"]["condition"] == "service_healthy"
    assert "healthcheck" in compose["services"]["postgres"]


def test_the_image_runs_as_a_user_that_is_not_root(dockerfile):
    users = re.findall(r"^USER\s+(\S+)", dockerfile, re.MULTILINE)
    assert users and users[-1].split(":")[0] not in ("root", "0")


def test_the_image_takes_the_commit_and_the_version_as_build_arguments(dockerfile):
    for arg in ("QTWIN_GIT_COMMIT", "QTWIN_VERSION"):
        assert re.search(rf"^ARG {arg}\b", dockerfile, re.MULTILINE), arg
    assert re.search(r"^ENV QTWIN_GIT_COMMIT=\$\{?QTWIN_GIT_COMMIT", dockerfile, re.MULTILINE)


def test_no_secret_is_built_into_the_image(dockerfile):
    assert not re.search(r"TOKEN|PASSWORD|DATABASE_URL|SENTRY_DSN", dockerfile)


def test_the_build_context_leaves_private_files_out():
    ignored = (REPO / ".dockerignore").read_text().split()
    for pattern in (".env", "md", "data", ".venv", ".git"):
        assert pattern in ignored, pattern
