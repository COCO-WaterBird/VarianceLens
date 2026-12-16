"""ENG-03 container: the Dockerfile, compose file and image check, without Docker.

The image itself is built and run only in CI (``container`` job of ``ci.yml``). These tests
check what can be checked from the files: the image copies only existing, non-ignored paths,
runs the demo commands of the Makefile as a non-root user on DuckDB with the offline model,
and the image check script catches secrets and local state.
"""

from __future__ import annotations

import importlib.util
import io
import json
import re
import tarfile
from fnmatch import fnmatch
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

from variancelens import pipeline, redaction
from variancelens.config import DEFAULT_DATASET, ROOT

DOCKERFILE = ROOT / "Dockerfile"
DOCKERIGNORE = ROOT / ".dockerignore"
COMPOSE = ROOT / "docker-compose.yml"
CI = ROOT / ".github" / "workflows" / "ci.yml"
CHECK_SCRIPT = ROOT / "scripts" / "check_container_image.py"


def instructions() -> list[tuple[str, str]]:
    text = DOCKERFILE.read_text(encoding="utf-8").replace("\\\n", " ")
    lines = [line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    return [(line.split(None, 1)[0], line.split(None, 1)[1]) for line in lines]


def image_env() -> dict[str, str]:
    env = {}
    for op, args in instructions():
        if op == "ENV":
            env.update(dict(re.findall(r"(\w+)=(\S+)", args)))
    return env


def ignore_patterns() -> list[str]:
    lines = DOCKERIGNORE.read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.startswith("#")]


def demo_commands() -> list[list[str]]:
    ((_, cmd),) = [i for i in instructions() if i[0] == "CMD"]
    argv = json.loads(cmd)
    assert argv[:2] == ["sh", "-c"]
    return [part.split() for part in argv[2].split(" && ")]


@pytest.fixture(scope="module")
def check() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_container_image", CHECK_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --------------------------------------------------------------------------- AC-NFR-001-4
def test_image_runs_the_makefile_demo_offline_on_duckdb_ac_nfr_001_4() -> None:
    """AC-NFR-001-4: the image's command is `make demo` without make, with no credential needed."""
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    demo = makefile.split("\ndemo:\n")[1].split("\n\n")[0]
    expected = [line.strip().removeprefix("uv run ").split() for line in demo.splitlines()]
    assert demo_commands() == expected
    parser = pipeline.build_parser()
    for argv in demo_commands():
        assert argv[:3] == ["python", "-m", "variancelens"]
        parser.parse_args(argv[3:])
    env = image_env()
    assert env["VARIANCELENS_BACKEND"] == "duckdb" and env["LLM_MODEL"] == "offline"
    assert env["VARIANCELENS_DUCKDB_PATH"].startswith("/tmp/")
    # DuckDB names the catalog after the file stem; the dataset name there breaks "dataset.table" (CI run 1).
    assert Path(env["VARIANCELENS_DUCKDB_PATH"]).stem != DEFAULT_DATASET
    assert env["PATH"].startswith("/app/.venv/bin:")


def test_image_is_pinned_locked_and_not_root_ac_nfr_001_4() -> None:
    ops = instructions()
    froms = [args for op, args in ops if op == "FROM"]
    assert froms == ["python:3.11-slim-bookworm"]
    copies = [args for op, args in ops if op == "COPY"]
    assert copies[0] == "--from=ghcr.io/astral-sh/uv:0.8.23 /uv /usr/local/bin/uv"
    runs = [args for op, args in ops if op == "RUN"]
    assert "uv sync --locked --no-dev --no-install-project" in runs and "uv sync --locked --no-dev" in runs
    users = [args for op, args in ops if op == "USER"]
    assert users == ["variancelens"]
    assert [op for op, _ in ops].index("USER") < [op for op, _ in ops].index("CMD")


def test_image_copies_only_existing_files_that_are_not_ignored_ac_nfr_001_4() -> None:
    """AC-NFR-001-4: every path the image needs is in the build context; nothing is copied wholesale."""
    patterns = ignore_patterns()
    sources = []
    for op, args in instructions():
        if op == "COPY" and not args.startswith("--from"):
            *paths, _target = args.split()
            sources += paths
    assert "." not in sources and "./" not in sources
    for source in sources:
        path = source.rstrip("/")
        assert (ROOT / path).exists(), source
        assert not any(fnmatch(path, p.rstrip("/")) or fnmatch(path + "/", p) for p in patterns), source
    assert {"src/", "sql/", "config/", "prompts/", "schemas/", "data/sample/", "uv.lock"} <= set(sources)


def test_compose_runs_one_service_without_secrets_ac_nfr_001_4() -> None:
    compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    assert list(compose["services"]) == ["variancelens"]
    service = compose["services"]["variancelens"]
    assert service["build"] == "." and service["image"] == "variancelens:local"
    assert service["environment"] == {"VARIANCELENS_BACKEND": "duckdb", "LLM_MODEL": "offline"}
    assert service["volumes"] == ["./outputs:/app/outputs", "./runs:/app/runs"]
    assert service["user"] == "${VARIANCELENS_UID:-10001}:${VARIANCELENS_GID:-10001}"
    assert "env_file" not in service and "secrets" not in compose and "secrets" not in service


def test_ci_builds_runs_and_checks_the_image_ac_nfr_001_4() -> None:
    ci = yaml.safe_load(CI.read_text(encoding="utf-8"))
    job = ci["jobs"]["container"]
    steps = {s.get("name", s.get("uses")): s for s in job["steps"]}
    assert list(steps) == [
        "actions/checkout@v4",
        "Use an empty Docker config (anonymous pulls)",
        "Build the image",
        "Run the demo in the container",
        "Check the image for secrets and local state",
        "Upload the container's report",
    ]
    empty_config = steps["Use an empty Docker config (anonymous pulls)"]["run"]
    assert 'echo "DOCKER_CONFIG=$RUNNER_TEMP/docker-config" >> "$GITHUB_ENV"' in empty_config
    assert "keys[]" in empty_config and "cat " not in empty_config  # registry names only, never credentials
    assert steps["Build the image"]["run"] == "docker compose build"
    run = steps["Run the demo in the container"]["run"]
    assert "docker compose run --rm variancelens" in run
    assert "test -s outputs/variancelens/report_2026-11.md" in run
    assert (
        "python3 scripts/check_container_image.py image.tar image_env.json"
        in steps["Check the image for secrets and local state"]["run"]
    )
    assert "env" not in job and "secrets." not in CI.read_text(encoding="utf-8")


# --------------------------------------------------------------------------- AC-NFR-002-7
def test_build_context_leaves_out_secrets_and_local_state_ac_nfr_002_7() -> None:
    patterns = ignore_patterns()
    for required in (".env", ".agent/", ".ai/", ".git/", "outputs/", "runs/", "data/raw/", "*.duckdb"):
        assert required in patterns, required
    assert "!.env.example" in patterns


def _tar(tmp_path: Path, files: dict[str, bytes]) -> str:
    path = tmp_path / "image.tar"
    with tarfile.open(path, "w") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return str(path)


CLEAN = {
    "app/src/variancelens/config.py": b"ROOT = 1\n",
    "app/data/sample/focus_billing.csv": b"a,b\n1,2\n",
    "app/.venv/lib/python3.11/site-packages/certifi/cacert.pem": b"-----BEGIN CERTIFICATE-----\n",
    "app/.env.example": b"SLACK_WEBHOOK_URL=\n",
    "usr/local/lib/python3.11/os.py": b"import abc\n",
}


def test_image_check_passes_a_clean_image_ac_nfr_002_7(check: ModuleType, tmp_path: Path, capsys: Any) -> None:
    env = tmp_path / "env.json"
    env.write_text(json.dumps(["PATH=/app/.venv/bin:/usr/bin", "LLM_MODEL=offline"]), encoding="utf-8")
    assert check.main([_tar(tmp_path, CLEAN), str(env)]) == 0
    assert "image check passed" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("name", "data", "problem"),
    [
        ("app/.env", b"X=1\n", "environment file"),
        ("app/.env.local", b"X=1\n", "environment file"),
        ("root/.env", b"X=1\n", "environment file"),
        ("app/.agent/notes.md", b"hi\n", "local folder .agent"),
        ("app/.git/config", b"[core]\n", "local folder .git"),
        ("app/gcp-key.json", b"{}", "key, credentials or local data file"),
        ("app/config/service_account_prod.json", b"{}", "key, credentials or local data file"),
        ("app/data/local_warehouse.duckdb", b"\0", "key, credentials or local data file"),
        ("app/outputs/variancelens/report_2026-11.md", b"# r\n", "generated file baked into the image"),
        ("app/config/owners.yaml", b"hook: https://hooks.slack.com/services/T0/B0/abc\n", "credential-like value"),
        ("app/src/x.py", b"KEY = 'sk-" + b"a" * 24 + b"'\n", "credential-like value"),
        ("app/src/y.py", b"-----BEGIN RSA PRIVATE KEY-----\n", "credential-like value"),
    ],
)
def test_image_check_finds_secrets_and_local_state_ac_nfr_002_7(
    check: ModuleType, tmp_path: Path, capsys: Any, name: str, data: bytes, problem: str
) -> None:
    env = tmp_path / "env.json"
    env.write_text("[]", encoding="utf-8")
    assert check.main([_tar(tmp_path, {**CLEAN, name: data}), str(env)]) == 1
    out = capsys.readouterr().out
    assert f"::error::{name}: " in out and problem in out
    for secret in (b"hooks.slack", b"sk-", b"BEGIN RSA"):  # a finding never prints any part of the secret
        assert secret.decode() not in out or secret not in data


def test_image_check_refuses_secret_variables_ac_nfr_002_7(check: ModuleType, tmp_path: Path, capsys: Any) -> None:
    env = tmp_path / "env.json"
    env.write_text(json.dumps(["LLM_MODEL=offline", "GEMINI_API_KEY=x", "SLACK_WEBHOOK_URL=y"]), encoding="utf-8")
    assert check.main([_tar(tmp_path, CLEAN), str(env)]) == 1
    out = capsys.readouterr().out
    assert "image environment sets GEMINI_API_KEY" in out and "image environment sets SLACK_WEBHOOK_URL" in out
    assert "LLM_MODEL" not in out
    assert check.SECRET_NAME_SUFFIXES == redaction.SECRET_NAME_SUFFIXES
    assert check.env_problems(f"{k}=v" for k in image_env()) == []


def test_only_the_base_images_public_gpg_key_is_allowed_ac_nfr_002_7(check: ModuleType) -> None:
    """AC-NFR-002-7: the python image sets GPG_KEY (a public key fingerprint, CI run on PR #28); nothing else passes."""
    assert check.PUBLIC_BASE_IMAGE_VARIABLES == {"GPG_KEY"}
    assert check.env_problems(["GPG_KEY=A035C8C19219BA821ECEA86B64E628F8D684696D", "PYTHON_VERSION=3.11.14"]) == []
    assert check.env_problems(["gpg_key=x", "MY_GPG_KEY=x"]) == [
        "image environment sets gpg_key",
        "image environment sets MY_GPG_KEY",
    ]
    assert "GPG_KEY" not in image_env()  # our Dockerfile never sets it itself
