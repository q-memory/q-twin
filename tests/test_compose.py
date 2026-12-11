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


def test_the_api_migrates_once_then_serves_with_its_processes(compose, dockerfile):
    """The migration runs once, in the start command, before `engine.serve` starts the API's processes (G-01)."""
    command = compose["services"]["engine-api"].get("command") or dockerfile
    command = command if isinstance(command, str) else " ".join(command)
    assert "alembic upgrade head" in command and "python -m engine.serve" in command
    assert command.index("alembic upgrade head") < command.index("python -m engine.serve")
    assert "uvicorn" not in command, "engine.serve starts uvicorn with the settings checked"


def test_the_api_gets_its_number_of_processes(compose):
    assert environment(compose["services"]["engine-api"])["QTWIN_API_PROCESSES"] == "${QTWIN_API_PROCESSES:-1}"
    assert "QTWIN_API_PROCESSES" not in environment(compose["services"]["engine-worker"])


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


def test_the_image_copies_every_package_the_project_installs(dockerfile):
    """The studies import `theme`; a package left out of the image installs nothing and fails at run time."""
    include = re.search(r"^include = \[(.*)\]", (REPO / "pyproject.toml").read_text(), re.MULTILINE).group(1)
    packages = re.findall(r'"([a-z_]+)\*"', include)
    assert {"engine", "qmemory_sim", "studies", "theme"} <= set(packages)
    for package in packages:
        assert re.search(rf"^COPY {package} \./{package}$", dockerfile, re.MULTILINE), package


def test_no_secret_is_built_into_the_image(dockerfile):
    assert not re.search(r"TOKEN|PASSWORD|DATABASE_URL|SENTRY_DSN", dockerfile)


def test_the_build_context_leaves_private_files_out():
    ignored = (REPO / ".dockerignore").read_text().split()
    for pattern in (".env", "md", "data", ".venv", ".git"):
        assert pattern in ignored, pattern


# ----- the worker (J-04)


def test_the_worker_runs_the_same_image_with_its_own_command(compose):
    services = compose["services"]
    assert "engine-worker" in services
    worker = services["engine-worker"]
    assert worker["image"] == services["engine-api"]["image"]
    assert worker["command"] == ["python", "-m", "engine.worker"]
    assert "build" not in worker and "expose" not in worker


def test_the_worker_waits_for_the_api_which_migrates_the_database(compose):
    assert compose["services"]["engine-worker"]["depends_on"]["engine-api"]["condition"] == "service_healthy"


def test_the_worker_shares_the_data_volume_and_the_database_with_the_api(compose):
    api, worker = compose["services"]["engine-api"], compose["services"]["engine-worker"]
    assert "engine-data:/data" in api["volumes"] and "engine-data:/data" in worker["volumes"]
    assert environment(worker)["QTWIN_ENGINE_DATABASE_URL"] == environment(api)["QTWIN_ENGINE_DATABASE_URL"]


def test_the_worker_gets_its_settings_and_no_service_token(compose):
    env = environment(compose["services"]["engine-worker"])
    for name in ("QTWIN_WORKER_SLOTS", "QTWIN_WORKER_CORES", "QTWIN_WORKER_HEARTBEAT_S", "QTWIN_WORKER_LOST_S"):
        assert name in env, name
    assert "QTWIN_ENGINE_TOKEN" not in env and "QTWIN_ENGINE_TOKEN_NEXT" not in env


def test_the_worker_container_has_one_cpu_and_memory_cap_from_variables(compose):
    worker = compose["services"]["engine-worker"]
    for key in ("cpus", "mem_limit"):
        assert VARIABLE.search(str(worker[key])), key
    assert "stop_grace_period" in worker


# ----- the image (W-03): the examples folder, the hashed lock, the pinned base image and CI (F10)


def test_the_examples_folder_is_mounted_read_only_for_the_operator(compose):
    """`python -m engine.examples load /examples` runs in engine-api (X-02). The folder is a required variable with
    no default: a default could only name a folder of a checkout, and a server has none (G-04), so a server's
    settings must name its own folder. `.env.example` names this repository's made-up packs."""
    api = compose["services"]["engine-api"]
    mounts = [m for m in api["volumes"] if isinstance(m, str) and m.rsplit(":", 2)[1:2] == ["/examples"]]
    assert len(mounts) == 1, api["volumes"]
    match = VARIABLE.fullmatch(mounts[0].rsplit(":", 2)[0])
    assert match and match.group(1) == "QTWIN_EXAMPLES_DIR" and match.group(2) == ":?", mounts[0]
    assert mounts[0].endswith(":/examples:ro")
    assert "/examples" not in str(compose["services"]["engine-worker"]["volumes"])


def test_nothing_is_mounted_from_a_checkout(compose):
    """On a server there is no checkout (G-04): no service mounts a path of this repository, and only engine-api
    is built from it, which compose skips when the image is already loaded."""
    for name, service in compose["services"].items():
        for mount in service.get("volumes", []):
            source = mount.rsplit(":", 2)[0] if isinstance(mount, str) else mount.get("source", "")
            assert not source.startswith("."), f"{name} mounts {source}"
    assert [name for name, service in compose["services"].items() if "build" in service] == ["engine-api"]


def test_the_examples_folder_setting_is_in_the_example_file():
    folder = read_env_file(REPO / ".env.example").get("QTWIN_EXAMPLES_DIR", "")
    assert folder.startswith("./") and (REPO / folder).is_dir(), folder


def lock_pins() -> dict[str, list[str]]:
    """constraints/engine.txt as {name: [hashes]}."""
    pins: dict[str, list[str]] = {}
    name = None
    for line in (REPO / "constraints" / "engine.txt").read_text().splitlines():
        if match := re.match(r"^([A-Za-z0-9_.-]+)==\S+", line):
            name = match.group(1).lower().replace("_", "-")
            pins[name] = []
        elif match := re.search(r"--hash=sha256:([0-9a-f]{64})", line):
            pins[name].append(match.group(1))
    return pins


def test_every_pin_of_the_lock_carries_its_hashes():
    pins = lock_pins()
    assert pins and all(pins.values()), sorted(name for name, hashes in pins.items() if not hashes)
    assert "setuptools" in pins, "the build backend is installed from the lock too"


def test_the_lock_covers_what_the_image_installs():
    """The `engine` and `sentry` extras and the base dependencies of pyproject.toml; `make lock` rewrites the file."""
    import tomllib

    project = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]
    wanted = project["dependencies"] + project["optional-dependencies"]["engine"]
    wanted += project["optional-dependencies"]["sentry"]
    names = {re.match(r"[A-Za-z0-9_.-]+", item).group(0).lower().replace("_", "-") for item in wanted}
    missing = sorted(names - set(lock_pins()))
    assert not missing, f"run `make lock`: {missing}"


def test_the_image_installs_only_from_the_hashed_lock(dockerfile):
    assert re.search(r"pip install --require-hashes --no-deps -r constraints/engine\.txt", dockerfile)
    assert re.search(r"pip install --no-deps --no-build-isolation --no-index \.", dockerfile)
    assert "pip check" in dockerfile
    assert re.search(r"^COPY constraints/engine\.txt ", dockerfile, re.MULTILINE)


def test_the_base_image_is_pinned_by_digest(dockerfile):
    assert re.search(r"^FROM python:3\.12-slim@sha256:[0-9a-f]{64}$", dockerfile, re.MULTILINE)


def test_the_image_never_installs_the_private_plug_in(dockerfile):
    """The image installs the lock and the project, nothing else (N-5 decides only about the hosted image)."""
    installs = re.findall(r"pip install ([^\\&\n]*)", dockerfile)
    assert sorted(i.strip() for i in installs) == [
        "--no-deps --no-build-isolation --no-index .", "--require-hashes --no-deps -r constraints/engine.txt"]
    assert not any("calibration" in name for name in lock_pins())


@pytest.fixture(scope="module")
def workflow():
    return (REPO / ".github" / "workflows" / "ci.yml").read_text()


def test_every_action_is_pinned_by_commit_with_its_tag_in_a_comment(workflow):
    uses = re.findall(r"uses:\s*(\S+)(.*)$", workflow, re.MULTILINE)
    assert uses
    for action, rest in uses:
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", action), action
        assert re.search(r"#\s*v\d+\.\d+\.\d+", rest), f"{action}: no tag in a comment"


def test_ci_audits_the_lock_and_pins_its_tools(workflow):
    assert re.search(r"pip-audit\b.*--require-hashes.*-r constraints/engine\.txt", workflow)
    for tool in ("pip-audit", "pip-licenses"):
        assert re.search(rf"pip install [^\n]*{tool}==\d", workflow), tool


# ----- G-09 (the review's F7): a server that forgets QTWIN_ENV runs as production


def test_compose_defaults_to_production(compose):
    """Production refuses short tokens and serves no documentation pages; development must be asked for, as
    `.env.example` does."""
    for name in ("engine-api", "engine-worker"):
        assert environment(compose["services"][name])["QTWIN_ENV"] == "${QTWIN_ENV:-production}", name
    assert read_env_file(REPO / ".env.example")["QTWIN_ENV"] == "development"


# ----- G-09 (the review's F8): the engine connects as a role of its own, not as the database's superuser


def test_the_engine_connects_as_its_own_role(compose):
    for name in ("engine-api", "engine-worker"):
        url = environment(compose["services"][name])["QTWIN_ENGINE_DATABASE_URL"]
        assert url.startswith("postgresql+psycopg://${QTWIN_DB_USER:-qtwin_engine}:${QTWIN_DB_PASSWORD:?"), url
        assert "POSTGRES_USER" not in url and "POSTGRES_PASSWORD" not in url, url


def test_the_database_makes_that_role_when_it_is_first_created(compose):
    """Inline in compose.yaml (`configs:`), so a server needs no file of the checkout (G-04)."""
    script = compose["configs"]["engine-role"]["content"]
    assert "NOSUPERUSER" in script and "NOCREATEDB" in script and "NOCREATEROLE" in script
    assert 'CREATE SCHEMA engine AUTHORIZATION :"role"' in script
    assert 'GRANT CONNECT, CREATE ON DATABASE :"db" TO :"role"' in script
    mounts = compose["services"]["postgres"]["configs"]
    assert mounts == [{"source": "engine-role", "target": "/docker-entrypoint-initdb.d/10-engine-role.sh",
                       "mode": 0o555}]
    env = environment(compose["services"]["postgres"])
    assert {"QTWIN_DB_USER", "QTWIN_DB_PASSWORD"} <= set(env)


def test_the_example_file_holds_the_engine_role_password():
    example = read_env_file(REPO / ".env.example")
    assert example.get("QTWIN_DB_PASSWORD", "").isalnum()


# ----- G-06: the worker and the database have no route out


def networks_of(service: dict) -> set[str]:
    return set(service.get("networks", ["default"]))     # a list, or a mapping by network name


def test_the_worker_and_the_database_are_on_a_network_with_no_route_out(compose):
    """Landlock stops a study's TCP; this stops the rest (UDP among it): the worker's container has no route to
    the internet. engine-api is on it too, to reach the database, and on the default network, where a server's
    override publishes its port."""
    internal = [name for name, network in (compose.get("networks") or {}).items() if (network or {}).get("internal")]
    assert len(internal) == 1, compose.get("networks")
    services = compose["services"]
    assert networks_of(services["engine-worker"]) == set(internal)
    assert networks_of(services["postgres"]) == set(internal)
    assert networks_of(services["engine-api"]) == {"default", *internal}


def test_the_worker_gets_the_sandbox_setting_on_by_default(compose):
    assert environment(compose["services"]["engine-worker"])["QTWIN_SANDBOX"] == "${QTWIN_SANDBOX:-on}"
    assert "QTWIN_SANDBOX" not in environment(compose["services"]["engine-api"])


def test_the_api_gets_the_host_factor_of_its_estimates(compose):
    """The estimates in validate's answer and on a new job are worked out by engine-api; the worker reads none."""
    assert environment(compose["services"]["engine-api"])["QTWIN_HOST_FACTOR"] == "${QTWIN_HOST_FACTOR:-1.0}"
    assert "QTWIN_HOST_FACTOR" not in environment(compose["services"]["engine-worker"])
