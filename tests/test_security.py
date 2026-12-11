"""The security review of the engine (W-06): one test for each finding that a test can show.

A finding that is fixed has a test that passes. A finding that is only proposed has a test marked `xfail(strict=True)`:
it shows the gap today and fails the suite the day the gap is closed, so its mark is then removed.
"""
import os
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

from engine import worker
from engine.api.packs import validate_files
from engine.config import ConfigError, load_settings
from engine.log import init_error_reports
from engine.middleware import MAX_BODY_BYTES
from qmemory_sim.packs import MAX_EXPANDED_CHARS, TEXT_FILES, load_pack_texts

REPO = Path(__file__).resolve().parent.parent
PACK = REPO / "tests" / "packs" / "tiny-mesh-4"
DEV = {"QTWIN_ENGINE_DATABASE_URL": "postgresql+psycopg://qtwin:qtwin@localhost:5432/qtwin",
       "QTWIN_ENGINE_TOKEN": "dev-only-token"}


def texts(**changes: str) -> dict[str, str]:
    files = {key: (PACK / name).read_text(encoding="utf-8") for key, name in TEXT_FILES.items()}
    return {**files, **changes}


# ---------- the pack loader: a text may not stand for far more than itself


def long_key_over_many_values(key_chars: int, values: int) -> str:
    """One long key (an explicit `?` key, which has no length limit) over many short values, no alias at all: each
    value's key path repeats the long key."""
    return "\n".join([f"? {'k' * key_chars}", ":", *(f"  s{i}: 1" for i in range(values))]) + "\n"


def long_value_behind_many_aliases(value_chars: int, uses: int) -> str:
    """A leaf whose status is a long text, used again and again through an alias: each use is an error that quotes
    the status."""
    leaf = f"x: &x {{value: 1, status: {'s' * value_chars}, source: a}}"
    return leaf + "\nsection:\n" + "".join(f"  k{i}: *x\n" for i in range(uses))


@pytest.mark.parametrize("profile", [long_key_over_many_values(50_000, 16_000),
                                     long_value_behind_many_aliases(60_000, 15_000)],
                         ids=["long-key", "long-alias"])
def test_a_text_that_stands_for_far_more_than_itself_is_refused_quickly(profile):
    """Before the fix one such 230 kB text took about 4 GB of memory and gave an 800 MB validate answer."""
    assert len(profile.encode()) < 256 * 1024
    started = time.monotonic()
    answer = validate_files(texts(profile=profile))
    assert time.monotonic() - started < 5
    assert not answer["ok"]
    assert [(e["file"], e["path"]) for e in answer["errors"]] == [("profile.yaml", "profile.yaml")]
    assert "more than" in answer["errors"][0]["message"]
    assert len(str(answer)) < 100_000


def test_the_made_up_packs_are_far_inside_the_expansion_limit():
    for name in ("tiny-mesh-4", "demo-mesh-6", "demo-mesh-16"):
        folder = REPO / "tests" / "packs" / name
        files = {key: (folder / file).read_text(encoding="utf-8") for key, file in TEXT_FILES.items()}
        assert load_pack_texts(files).ok, name
    assert MAX_EXPANDED_CHARS >= 16 * 256 * 1024


# ---------- error reports carry no frame's local values and no request body


def test_error_reports_send_no_local_values_and_no_request_body(monkeypatch):
    """A frame's locals hold the ASGI scope, whose raw headers carry the service token, and a request body holds a
    user's pack texts: neither may reach the error-report service."""
    calls = []
    fake = types.ModuleType("sentry_sdk")
    fake.init = lambda **kwargs: calls.append(kwargs)
    monkeypatch.setitem(sys.modules, "sentry_sdk", fake)
    assert init_error_reports(load_settings({**DEV, "SENTRY_DSN": "https://key@errors.example/1"})) is True
    [options] = calls
    assert options["send_default_pii"] is False
    assert options["include_local_variables"] is False
    assert options["max_request_body_size"] == "never"


# ---------- a study cannot read the worker's environment or memory


PROBE = "W06_PROBE_VALUE"


def _process(refuse: bool) -> subprocess.Popen:
    code = ("import sys, time\n"
            "from engine.worker import refuse_inspection\n"
            f"print(refuse_inspection() if {refuse} else 'left', flush=True)\n"
            "time.sleep(30)\n")
    return subprocess.Popen([sys.executable, "-c", code], cwd=REPO, stdout=subprocess.PIPE,
                            env={**os.environ, "W06_PROBE": PROBE})


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the engine runs on Linux")
def test_a_process_of_the_same_user_reads_another_s_environment_unless_it_refuses():
    """Without the call, any process of the worker's user (a study among them) reads its environment; with it, no
    process but root's can."""
    for refuse, readable in ((False, True), (True, False)):
        process = _process(refuse)
        try:
            said = process.stdout.readline().strip()
            assert said == (b"True" if refuse else b"left")
            if readable:
                assert PROBE.encode() in Path(f"/proc/{process.pid}/environ").read_bytes()
            else:
                with pytest.raises(PermissionError):
                    Path(f"/proc/{process.pid}/environ").read_bytes()
        finally:
            process.kill()
            process.wait()


def test_the_worker_refuses_inspection_before_it_reads_its_settings(monkeypatch):
    order = []
    monkeypatch.setattr(worker, "refuse_inspection", lambda: order.append("refuse") or True)

    def settings(**_):
        order.append("settings")
        raise ConfigError("stop here")

    monkeypatch.setattr(worker, "load_settings", settings)
    assert worker.main([]) == 2
    assert order == ["refuse", "settings"]


# ---------- F5 (G-07): the whole body has a limit, checked before the body is read


def test_a_body_far_over_every_limit_is_refused_before_it_is_read(client, auth):
    body = b'{"files": {"readme": "' + b"x" * (32 * 1024 * 1024) + b'"}}'
    answer = client.post("/v1/packs/validate", content=body,
                         headers={**auth, "Content-Type": "application/json"})
    assert answer.status_code == 413
    assert answer.json() == {"error": {"code": "too_large",
                                       "message": f"The request body is over {MAX_BODY_BYTES // 2**20} MiB"}}


def test_a_body_sent_without_its_length_is_counted_as_it_comes(client, auth):
    """No Content-Length (chunked): the limit is counted on the bytes received, and the call is refused."""
    def chunks():
        for _ in range(12):
            yield b"x" * (1024 * 1024)

    answer = client.post("/v1/packs/validate", content=chunks(),
                         headers={**auth, "Content-Type": "application/json"})
    assert answer.status_code == 413


def test_the_limit_holds_every_valid_request():
    """Six pack texts at their limit and a form state at its limit, each JSON-escaped at the worst (a character
    of one byte written as \\u0000, six), still fit: a valid save is never refused."""
    from engine.api.projects import MAX_FORM_STATE
    from qmemory_sim.packs import MAX_TEXT_BYTES

    assert MAX_BODY_BYTES >= 6 * MAX_TEXT_BYTES * 6 + MAX_FORM_STATE
    assert MAX_BODY_BYTES <= 16 * 2**20


def test_a_body_under_the_limit_is_read_as_before(client, auth):
    body = b'{"files": {"readme": "' + b"x" * (300 * 1024) + b'"}}'
    answer = client.post("/v1/packs/validate", content=body, headers={**auth, "Content-Type": "application/json"})
    assert answer.status_code == 400 and answer.json()["error"]["code"] == "bad_request"


# ---------- F4 (G-06): a study runs in the kernel's Landlock sandbox, with no network and only its own files


def _landlock_abi() -> int:
    from engine import sandbox

    return sandbox.abi()


def _as_a_study(code: str, home: Path) -> subprocess.CompletedProcess:
    """Run `code` the way the worker starts a study: its command (`nice`, the sandbox's launcher, the study), its
    environment, its own process group, its job folder, which is the one folder it may write here."""
    settings = load_settings({**DEV, "QTWIN_GIT_COMMIT": "abc1234"})
    argv = worker.study_command([sys.executable, "-c", code], [], write=[home])
    return subprocess.run(argv, cwd=home, env=worker.child_env(settings, home),
                          process_group=0, capture_output=True, text=True, timeout=30, check=False)


@pytest.mark.skipif(_landlock_abi() < 4, reason="needs Landlock with TCP rules (ABI 4): not checked on this kernel")
def test_a_study_cannot_reach_the_network(tmp_path):
    import socket

    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
        done = _as_a_study(f"import socket; socket.create_connection(('127.0.0.1', {port}), timeout=5); print('in')",
                           tmp_path)
    assert done.stdout.strip() != "in"
    assert "PermissionError" in done.stderr


@pytest.mark.skipif(_landlock_abi() < 1, reason="needs Landlock: not checked on this kernel")
def test_a_study_cannot_read_another_tenants_files(tmp_path):
    other = tmp_path / "data" / "tenants" / "7c2e9a41-1d3b-4e8f-a6c5-9b0d2f4e6a81" / "projects" / "p_x"
    other.mkdir(parents=True)
    (other / "secret.txt").write_text("another tenant's result\n", encoding="utf-8")
    home = tmp_path / "data" / "jobs" / "j_1"
    home.mkdir(parents=True)
    done = _as_a_study(f"print(open({str(other / 'secret.txt')!r}).read())", home)
    assert "another tenant" not in done.stdout
    assert "PermissionError" in done.stderr
