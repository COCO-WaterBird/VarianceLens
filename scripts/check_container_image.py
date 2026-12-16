"""Check an exported VarianceLens image for secrets and local state (ENG-03, AC-NFR-002-7).

CI exports the container's file system and its environment, then runs this script:

    cid="$(docker create variancelens:local)"
    docker export "$cid" > image.tar
    docker image inspect --format '{{json .Config.Env}}' variancelens:local > image_env.json
    python3 scripts/check_container_image.py image.tar image_env.json

It fails (exit 1, one line per problem) when the application folder holds a ``.env`` file,
a key or credentials file, agent notes, git metadata, a DuckDB file or generated outputs;
when any project file contains a webhook URL, an API key or a private key; or when the
image environment sets a secret-named variable. Standard library only, so it runs on the
CI runner without the project's environment.
"""

from __future__ import annotations

import json
import re
import sys
import tarfile
from collections.abc import Iterable
from pathlib import PurePosixPath

APP = PurePosixPath("app")
# Same suffixes as variancelens.redaction.SECRET_NAME_SUFFIXES (a unit test keeps them equal).
SECRET_NAME_SUFFIXES = ("_KEY", "_TOKEN", "_SECRET", "PASSWORD", "_WEBHOOK_URL")
# Set by the official python base image, not by us: GPG_KEY is the fingerprint of the Python release
# manager's public key, used to verify the source build (public, not a secret). Nothing else is allowed.
PUBLIC_BASE_IMAGE_VARIABLES = {"GPG_KEY"}
FORBIDDEN_DIRS = {".agent", ".ai", ".claude", ".git", ".github"}
FORBIDDEN_SUFFIXES = {".duckdb", ".pem", ".p12", ".key", ".docx"}
FORBIDDEN_NAME = re.compile(r"(?i)^(.*-key\.json|.*credentials.*\.json|service[-_]account.*\.json)$")
SECRET_TEXT = re.compile(
    rb"https://hooks\.slack(?:-gov)?\.com/services/\S+"
    rb"|\bsk-[A-Za-z0-9_-]{20,}"
    rb"|\bAIza[0-9A-Za-z_-]{30,}"
    rb"|\bxox[abposr]-[A-Za-z0-9-]{10,}"
    rb"|\bgh[pousr]_[A-Za-z0-9]{20,}"
    rb"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
)
MAX_SCANNED_BYTES = 5 * 1024 * 1024


def _project_path(name: str) -> PurePosixPath | None:
    """The path below /app, or None for the base image, the virtualenv and anything else outside the project."""
    path = PurePosixPath(name.removeprefix("./").lstrip("/"))
    if path.parts[:1] != APP.parts or len(path.parts) < 2 or path.parts[1] == ".venv":
        return None
    return PurePosixPath(*path.parts[1:])


def path_problems(name: str, is_file: bool) -> list[str]:
    base = PurePosixPath(name).name
    problems = []
    if base == ".env" or (base.startswith(".env.") and base != ".env.example"):
        problems.append(f"{name}: environment file")
    path = _project_path(name)
    if path is None:
        return problems
    if FORBIDDEN_DIRS & set(path.parts):
        problems.append(f"{name}: local folder {sorted(FORBIDDEN_DIRS & set(path.parts))[0]} in the image")
    if is_file and (path.suffix in FORBIDDEN_SUFFIXES or FORBIDDEN_NAME.match(base)):
        problems.append(f"{name}: key, credentials or local data file")
    if is_file and path.parts[0] in ("outputs", "runs"):
        problems.append(f"{name}: generated file baked into the image")
    return problems


def content_problems(name: str, data: bytes) -> list[str]:
    # The position only: printing any part of a real secret would leak it into the CI log.
    match = SECRET_TEXT.search(data)
    return [f"{name}: contains a credential-like value at byte {match.start()}"] if match else []


def env_problems(env: Iterable[str]) -> list[str]:
    problems = []
    for entry in env:
        key = entry.split("=", 1)[0]
        if key.upper().endswith(SECRET_NAME_SUFFIXES) and key not in PUBLIC_BASE_IMAGE_VARIABLES:
            problems.append(f"image environment sets {key}")
    return problems


def check_tar(path: str) -> list[str]:
    problems = []
    with tarfile.open(path) as tar:
        for member in tar:
            problems += path_problems(member.name, member.isfile())
            if member.isfile() and _project_path(member.name) is not None and member.size <= MAX_SCANNED_BYTES:
                handle = tar.extractfile(member)
                if handle is not None:
                    problems += content_problems(member.name, handle.read())
    return problems


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: check_container_image.py IMAGE_TAR IMAGE_ENV_JSON", file=sys.stderr)
        return 2
    tar_path, env_path = argv
    with open(env_path, encoding="utf-8") as handle:
        env = json.load(handle) or []
    problems = check_tar(tar_path) + env_problems(env)
    for problem in problems:
        print(f"::error::{problem}")
    if problems:
        return 1
    print("image check passed: no environment file, key file, local state or secret found")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
