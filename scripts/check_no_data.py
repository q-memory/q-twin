"""The no-data check: this repository is public and holds code only.

It fails when a file that git tracks, or would track, holds
- a server address (IPv4 outside the loopback and documentation ranges),
- an e-mail address (outside the documentation domains),
- a database URL on a host other than localhost or the compose service, or
- an internal name.

The list of internal names is not written here, because this file is public. It is read from the file
named by QTWIN_NODATA_TERMS: one regular expression per line; blank lines and lines starting with # are
skipped. Without that file the other searches still run, and the script says the name search was skipped.
A name that is found is counted, never printed, because CI logs are public too.

Run: python scripts/check_no_data.py   (exit 1 and a list of hits when something is found)
"""
from __future__ import annotations

import ipaddress
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache", "node_modules", "dist", "build"}

IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
ALLOWED_NETS = [ipaddress.ip_network(n) for n in ("127.0.0.0/8", "0.0.0.0/32", "192.0.2.0/24", "198.51.100.0/24",
                                                  "203.0.113.0/24")]
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@((?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})")
ALLOWED_MAIL_DOMAINS = ("example.com", "example.org", "example.net", "example", "test", "invalid")
DATABASE_URL = re.compile(r"\b(?:postgres(?:ql)?|mysql|mariadb|mongodb|redis)(?:\+[a-z0-9]+)?://([^\s\"'`<>)]+)")
ALLOWED_DATABASE_HOSTS = {"localhost", "127.0.0.1", "postgres"}


def is_server_address(text: str) -> bool:
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return False  # a version number such as 1.2.3.4000
    return not any(ip in net for net in ALLOWED_NETS)


def is_private_mail(domain: str) -> bool:
    domain = domain.lower()
    return not any(domain == allowed or domain.endswith("." + allowed) for allowed in ALLOWED_MAIL_DOMAINS)


def database_host(rest: str) -> str:
    """The host of a database URL, given the text after `://`. Empty for a placeholder such as ${HOST}."""
    host = rest.rsplit("@", 1)[-1]
    host = re.split(r"[/:?]", host, maxsplit=1)[0]
    return host if re.fullmatch(r"[A-Za-z0-9.-]*[A-Za-z0-9][A-Za-z0-9.-]*", host) else ""


def load_terms(path: str | Path | None) -> re.Pattern[str] | None:
    """The internal names as one pattern, or None when there is no terms file."""
    if not path or not Path(path).is_file():
        return None
    lines = [line.strip() for line in Path(path).read_text(encoding="utf-8").splitlines()]
    terms = [line for line in lines if line and not line.startswith("#")]
    return re.compile("|".join(f"(?:{t})" for t in terms), re.IGNORECASE) if terms else None


def files(root: Path) -> list[Path]:
    """The files git tracks or would track. Outside a git repository: every file under root."""
    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", "-C", str(root), *args], check=False, capture_output=True, text=True)

    listed = git("ls-files", "-co", "--exclude-standard", "-z")
    inside = git("rev-parse", "--show-toplevel")
    if listed.returncode == 0 and inside.returncode == 0 and Path(inside.stdout.strip()) == root.resolve():
        return [root / name for name in listed.stdout.split("\0") if name and (root / name).is_file()]
    return sorted(p for p in root.rglob("*") if p.is_file() and not SKIP_DIRS & set(p.relative_to(root).parts))


def scan(root: Path = ROOT, terms: re.Pattern[str] | None = None) -> list[str]:
    hits = []
    for path in files(root):
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue  # fonts and other binary files
        rel = path.relative_to(root).as_posix()
        for n, line in enumerate(text.splitlines(), 1):
            where = f"{rel}:{n}:"
            hits += [f"{where} server address {ip}" for ip in IPV4.findall(line) if is_server_address(ip)]
            # The user and password of a database URL are not an e-mail address: search the rest of the line.
            hits += [f"{where} e-mail address {m.group(0)}" for m in EMAIL.finditer(DATABASE_URL.sub(" ", line))
                     if is_private_mail(m.group(1))]
            for rest in DATABASE_URL.findall(line):
                host = database_host(rest)
                if host and host not in ALLOWED_DATABASE_HOSTS:
                    hits.append(f"{where} database URL on host {host}")
            names = len(terms.findall(line)) if terms else 0
            if names:
                hits.append(f"{where} internal name ({names}, not shown)")
    return hits


def main() -> int:
    terms = load_terms(os.environ.get("QTWIN_NODATA_TERMS"))
    if terms is None:
        print("no-data check: no terms file (QTWIN_NODATA_TERMS), the search for internal names was skipped",
              file=sys.stderr)
    hits = scan(ROOT, terms)
    for hit in hits:
        print(hit)
    print(f"no-data check: {len(hits)} hit(s)", file=sys.stderr)
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
