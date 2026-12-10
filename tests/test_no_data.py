"""The no-data check finds each kind of private value, and this repository holds none.

The planted values are put together at run time, so this file does not hold one itself.
"""
import importlib.util
import os
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("check_no_data", REPO / "scripts" / "check_no_data.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

SERVER_ADDRESS = "8.8." + "4.4"
MAIL = "ops" + "@" + "corp-mail.org"
DATABASE = "postgresql" + "://" + "app:secret" + "@" + "db.internal.corp/app"


def tree(tmp_path: Path, text: str) -> Path:
    """A small tree to scan, in its own folder so that a test's other files are not part of it."""
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "src" / "notes.md").write_text("first line\n" + text + "\n")
    return root


def test_a_server_address_is_found(tmp_path):
    hits = check.scan(tree(tmp_path, f"deploy to {SERVER_ADDRESS} tonight"))
    assert hits == [f"src/notes.md:2: server address {SERVER_ADDRESS}"]


def test_an_email_address_is_found(tmp_path):
    hits = check.scan(tree(tmp_path, f"write to {MAIL}"))
    assert hits == [f"src/notes.md:2: e-mail address {MAIL}"]


def test_a_database_url_on_a_real_host_is_found(tmp_path):
    hits = check.scan(tree(tmp_path, f"url = {DATABASE}"))
    assert hits == ["src/notes.md:2: database URL on host db.internal.corp"]


def test_an_internal_name_is_found_and_not_printed(tmp_path):
    terms = tmp_path / "terms.txt"
    terms.write_text("# private list\n\n\\bzzproject\nmrsecret\n")
    hits = check.scan(tree(tmp_path, "the ZZProject chip, by MrSecret"), terms=check.load_terms(terms))
    assert hits == ["src/notes.md:2: internal name (2, not shown)"]


@pytest.mark.parametrize("text", [
    "listen on 127.0.0.1 or 0.0.0.0",
    "documentation ranges 192.0.2.10, 198.51.100.7 and 203.0.113.99",
    "version 1.2.3.4000 is not an address",
    "ask someone@example.com or team@mail.example.org",
    "postgresql+psycopg://qtwin:qtwin@localhost:5432/qtwin",
    "postgresql+psycopg://${POSTGRES_USER}:${POSTGRES_PASSWORD}@postgres:5432/${POSTGRES_DB}",
    "a PostgreSQL URL (postgresql+psycopg://...)",
    "matrix = u @ v.conj().T",
])
def test_safe_values_are_not_hits(tmp_path, text):
    assert check.scan(tree(tmp_path, text)) == []


def test_binary_files_are_skipped(tmp_path):
    (tmp_path / "font.woff2").write_bytes(b"\xff\xfe\x00" + SERVER_ADDRESS.encode())
    assert check.scan(tmp_path) == []


def test_without_a_terms_file_the_name_search_is_skipped(tmp_path):
    assert check.load_terms(tmp_path / "missing.txt") is None
    assert check.load_terms(None) is None


def test_files_that_git_ignores_are_not_scanned(tmp_path):
    import subprocess
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text("private/\n")
    (tmp_path / "private").mkdir()
    (tmp_path / "private" / "hosts.txt").write_text(SERVER_ADDRESS + "\n")
    (tmp_path / "public.txt").write_text(SERVER_ADDRESS + "\n")
    assert check.scan(tmp_path) == [f"public.txt:1: server address {SERVER_ADDRESS}"]


def test_this_repository_holds_no_private_value():
    terms = check.load_terms(os.environ.get("QTWIN_NODATA_TERMS") or REPO / "md" / "platform" / "nodata_terms.txt")
    assert check.scan(REPO, terms=terms) == []
