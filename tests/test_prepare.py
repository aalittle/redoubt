"""scripts/prepare.sh, with stand-ins for the programs that would download things."""

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts" / "prepare.sh"
RIGHT = next(
    line.split('"')[1]
    for line in SCRIPT.read_text().splitlines()
    if line.startswith("weights_sha256=")
)
UV = """#!/bin/sh
echo "uv $*" >> "$LOG"
while [ $# -gt 0 ]; do
  if [ "$1" = --local-dir ]; then echo x > "$2/config.json"; echo x > "$2/model.safetensors"; fi
  shift
done
"""


@pytest.fixture
def home(tmp_path: Path) -> Path:
    (tmp_path / "bin").mkdir()
    return tmp_path


def prepare(home: Path, answer: str, sha: str = RIGHT) -> tuple[int, str, list[str]]:
    """The exit code, what was printed, and which programs ran."""
    stubs = {
        "uv": UV,
        "docker": '#!/bin/sh\necho "docker $*" >> "$LOG"\n',
        "uname": '#!/bin/sh\n[ "$1" = -s ] && echo Darwin || echo arm64\n',
        "shasum": f'#!/bin/sh\necho "{sha}  file"\n',
    }
    for name, text in stubs.items():
        (home / "bin" / name).write_text(text)
        (home / "bin" / name).chmod(0o755)
    log = home / "log"
    log.write_text("")
    path = f"{home / 'bin'}{os.pathsep}/usr/bin{os.pathsep}/bin"
    done = subprocess.run(
        [str(SCRIPT)],
        input=answer,
        capture_output=True,
        text=True,
        env={"HOME": str(home), "PATH": path, "LOG": str(log)},
    )
    return done.returncode, done.stdout + done.stderr, log.read_text().splitlines()


def model(home: Path) -> Path:
    return home / ".redoubt" / "models" / "c4ai-command-r7b-12-2024-4bit"


@pytest.mark.parametrize("answer", ["no\n", "", "y\n"])
def test_nothing_is_downloaded_without_a_yes(home: Path, answer: str) -> None:
    code, said, ran = prepare(home, answer)
    assert code == 1
    assert "4.54 GB" in said and "CC-BY-NC" in said  # said before anything starts
    assert ran == ["docker info"]
    assert not model(home).exists()


def test_a_yes_downloads_the_measured_model(home: Path) -> None:
    code, _, ran = prepare(home, "yes\n")
    assert code == 0
    assert "docker pull postgres:16" in ran
    assert any("--revision 2ae601b3d780410caacd2148c6c96e620144f22d" in line for line in ran)
    assert (model(home) / "config.json").is_file()


def test_a_different_model_is_not_installed(home: Path) -> None:
    code, said, _ = prepare(home, "yes\n", sha="0" * 64)
    assert code == 1 and "not the one" in said
    assert not model(home).exists()


def test_a_model_that_is_there_is_left_alone(home: Path) -> None:
    prepare(home, "yes\n")
    code, _, ran = prepare(home, "")
    assert code == 0
    assert not any("hf download" in line for line in ran)
