"""The calibration folder holds only the modules on the allow-list.

The company's own method lives in a private plug-in. This test stops a module arriving here by mistake.
The other import rules are contracts in pyproject.toml, checked by `make imports`.
"""
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
ALLOWED = {"__init__", "model", "ideal", "local_variance"}


def unexpected(folder: Path, allowed: set[str]) -> list[str]:
    if not folder.is_dir():
        return []
    names = [p.stem if p.is_file() else p.name for p in folder.iterdir() if p.name != "__pycache__"]
    return sorted(n for n in names if n not in allowed)


def test_a_module_that_is_not_on_the_list_is_reported(tmp_path):
    for name in ("__init__.py", "ideal.py", "closed_method.py"):
        (tmp_path / name).write_text("")
    (tmp_path / "vendor").mkdir()
    assert unexpected(tmp_path, ALLOWED) == ["closed_method", "vendor"]


def test_the_calibration_folder_holds_only_allowed_modules():
    assert unexpected(REPO / "qmemory_sim" / "calibration", ALLOWED) == []
