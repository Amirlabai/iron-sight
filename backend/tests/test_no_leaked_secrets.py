"""A secret from a local .env file must not be in a file that git tracks.

Runs only where .env files exist. Reports file and variable names, never values.
"""

import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[2]
SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|URI")
PUBLIC_NAME = re.compile(r"PUBLIC_KEY")
MIN_LENGTH = 8


def _secrets(env_text):
    """Yield (variable name, secret value)."""
    for line in env_text.splitlines():
        name, sep, value = line.partition("=")
        name, value = name.strip(), value.strip().strip("\"'")
        if not sep or name.startswith("#") or not SECRET_NAME.search(name) or PUBLIC_NAME.search(name):
            continue
        if "://" in value:
            value = urlsplit(value).password or ""  # only the password of a database address
        if len(value) >= MIN_LENGTH:
            yield name, value


def _leaks(secrets, root, files):
    found = set()
    for path in files:
        if path.is_file():
            content = path.read_bytes()
            found |= {(path.relative_to(root).as_posix(), name) for name, value in secrets if value.encode() in content}
    return sorted(found)


def test_no_env_secret_is_in_a_tracked_file():
    env_files = [p for p in (ROOT / ".env", *ROOT.glob("*/.env")) if p.is_file()]
    if not env_files:
        pytest.skip("no local .env files")
    secrets = {s for p in env_files for s in _secrets(p.read_text(encoding="utf-8"))}
    tracked = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True
    ).stdout.decode("utf-8").split("\0")
    leaks = _leaks(secrets, ROOT, [ROOT / name for name in tracked if name])
    del secrets  # pytest prints local variables in some modes
    assert leaks == [], "remove these secrets from the tracked files"


def test_detection(tmp_path):
    key, password = "x" * 12, "y" * 10
    env = (
        f'A_KEY="{key}"\nVAPID_PUBLIC_KEY={"z" * 12}\nMONGO_URI=mongodb+srv://u:{password}@h/?x=1\n'
        "PORT=8080\n#B_KEY=commented-out\nC_KEY="
    )
    secrets = set(_secrets(env))
    assert secrets == {("A_KEY", key), ("MONGO_URI", password)}
    (tmp_path / "bad.js").write_text(f"const k = env.K || '{key}';")
    (tmp_path / "good.js").write_text("const k = env.K || '';")
    assert _leaks(secrets, tmp_path, tmp_path.iterdir()) == [("bad.js", "A_KEY")]
