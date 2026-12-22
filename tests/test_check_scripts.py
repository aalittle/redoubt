"""The check script and the Stop hook, run for real against a fake `uv`.

The fake stands in for the tools, not for the scripts: what is tested is whether a failing tool
makes the script fail, and what the hook then tells Claude.
"""

import json
import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
CHECK = REPO / "scripts" / "check.sh"
STOP_HOOK = REPO / "scripts" / "stop_hook.sh"

# Records each call, and fails when the arguments contain the text in FAKE_UV_FAIL.
FAKE_UV = """#!/bin/sh
echo "$*" >> "$FAKE_UV_LOG"
case "$*" in *"$FAKE_UV_FAIL"*) echo "broken: $*"; exit 1 ;; esac
"""


@pytest.fixture
def fake_uv(tmp_path: Path) -> dict[str, str]:
    """An environment where `uv` is the fake. Every check passes unless FAKE_UV_FAIL is changed."""
    program = tmp_path / "bin" / "uv"
    program.parent.mkdir()
    program.write_text(FAKE_UV)
    program.chmod(0o755)
    return {
        **os.environ,
        "PATH": f"{program.parent}{os.pathsep}{os.environ['PATH']}",
        "FAKE_UV_LOG": str(tmp_path / "calls"),
        "FAKE_UV_FAIL": "matches nothing",
    }


def run_check(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([CHECK, *args], env=env, capture_output=True, text=True, check=False)


def calls(env: dict[str, str]) -> str:
    log = Path(env["FAKE_UV_LOG"])
    return log.read_text() if log.exists() else ""


def test_passes_when_every_tool_passes(fake_uv: dict[str, str]) -> None:
    done = run_check(fake_uv)
    assert done.returncode == 0
    assert "FAILED" not in done.stdout


@pytest.mark.parametrize(
    ("broken", "name"),
    [
        ("ruff check", "lint"),
        ("ruff format", "format"),
        ("pyright", "types"),
        ("web/build.py", "web page"),
        ("pytest", "tests"),
    ],
)
def test_one_failure_fails_the_script_and_the_rest_still_run(
    fake_uv: dict[str, str], broken: str, name: str
) -> None:
    done = run_check({**fake_uv, "FAKE_UV_FAIL": broken})
    assert done.returncode == 1
    failures = [line for line in done.stdout.splitlines() if line.startswith("FAILED")]
    assert failures == [f"FAILED: {name}"]
    assert len(calls(fake_uv).splitlines()) == 6  # the sync and all five checks


def test_a_failed_sync_stops_before_the_checks(fake_uv: dict[str, str]) -> None:
    done = run_check({**fake_uv, "FAKE_UV_FAIL": "sync"})
    assert done.returncode == 1
    assert "FAILED: dependencies" in done.stdout
    assert "ruff" not in calls(fake_uv)


def test_fast_leaves_out_the_tests_and_says_so(fake_uv: dict[str, str]) -> None:
    done = run_check(fake_uv, "--fast")
    assert done.returncode == 0
    assert "Tests did not run" in done.stdout
    assert "pyright" in calls(fake_uv)
    assert "pytest" not in calls(fake_uv)


def test_an_unknown_option_is_an_error(fake_uv: dict[str, str]) -> None:
    assert run_check(fake_uv, "--fats").returncode == 2
    assert calls(fake_uv) == ""


def run_hook(
    env: dict[str, str], cwd: Path = REPO, *, already_sent_back: bool = False
) -> subprocess.CompletedProcess[str]:
    event = {"cwd": str(cwd), "stop_hook_active": already_sent_back}
    return subprocess.run(
        [STOP_HOOK], input=json.dumps(event), env=env, capture_output=True, text=True, check=False
    )


def test_hook_says_nothing_when_the_checks_pass(fake_uv: dict[str, str]) -> None:
    done = run_hook(fake_uv)
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
    assert "pyright" in calls(fake_uv)  # quiet because they passed, not because they did not run


def test_hook_sends_a_failure_back_to_claude(fake_uv: dict[str, str]) -> None:
    done = run_hook({**fake_uv, "FAKE_UV_FAIL": "pyright"})
    assert done.returncode == 2  # the code that keeps Claude working
    assert "broken: run --locked pyright" in done.stderr
    assert "FAILED: types" in done.stderr


def test_hook_warns_the_person_instead_of_looping(fake_uv: dict[str, str]) -> None:
    done = run_hook({**fake_uv, "FAKE_UV_FAIL": "pyright"}, already_sent_back=True)
    assert done.returncode == 0
    assert "still fail after one repair attempt: types" in json.loads(done.stdout)["systemMessage"]


def test_hook_ignores_other_repositories(fake_uv: dict[str, str], tmp_path: Path) -> None:
    other = tmp_path / "other"
    (other / "scripts").mkdir(parents=True)
    script = other / "scripts" / "check.sh"
    script.write_text(f"#!/bin/sh\ntouch {tmp_path}/ran\nexit 1\n")
    script.chmod(0o755)
    subprocess.run(["git", "init", "--quiet", other], check=True)
    assert run_hook(fake_uv, other).returncode == 0
    assert not (tmp_path / "ran").exists()
