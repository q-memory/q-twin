"""The README keeps up with the code: every setting, every `make` target and the token change are in it."""
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def readme():
    return (REPO / "README.md").read_text()


def section(text: str, heading: str) -> str:
    match = re.search(rf"^##+ {re.escape(heading)}\n(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
    assert match, f"no section {heading!r}"
    return match.group(1)


def test_every_setting_the_engine_reads_is_in_the_settings_table(readme):
    read = set(re.findall(r'get\("([A-Z0-9_]+)"', (REPO / "engine" / "config.py").read_text()))
    read |= set(re.findall(r'(?:choice|at_least_one|positive)\("([A-Z0-9_]+)"', (REPO / "engine" / "config.py").read_text()))
    assert {"QTWIN_ENV", "QTWIN_GIT_COMMIT", "QTWIN_ENGINE_TOKEN"} <= read
    table = section(readme, "Settings")
    missing = sorted(name for name in read if f"`{name}`" not in table)
    assert not missing, missing


def test_every_name_of_the_example_file_is_explained(readme):
    names = re.findall(r"^([A-Z0-9_]+)=", (REPO / ".env.example").read_text(), re.MULTILINE)
    missing = sorted(name for name in names if f"`{name}`" not in readme)
    assert not missing, missing


def test_every_make_target_is_listed(readme):
    phony = re.search(r"^\.PHONY:(.*)$", (REPO / "Makefile").read_text(), re.MULTILINE).group(1).split()
    targets = section(readme, "Make targets")
    missing = sorted(t for t in phony if f"`make {t}`" not in targets)
    assert not missing, missing


def test_the_token_change_is_written_in_three_steps(readme):
    steps = re.findall(r"^\d\. ", section(readme, "Changing the token"), re.MULTILINE)
    assert len(steps) == 3
    assert "QTWIN_ENGINE_TOKEN_NEXT" in section(readme, "Changing the token")


def test_the_licence_is_named(readme):
    assert "FSL-1.1-ALv2" in section(readme, "Licence")


def test_the_compose_commands_publish_no_port(readme):
    assert "-p 8000" not in readme and "8000:8000" not in readme
