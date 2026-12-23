"""Run a Python program that a model wrote, inside a boundary the kernel enforces.

See ADR 0024 and docs/technical-design.md section 6a. The boundary is the macOS seatbelt profile
below, not this module and not Python: the program may do anything Python can, including calling C,
and the kernel refuses what the profile doesn't allow. It can read one snapshot file and the
interpreter's own files. It has no network, can't write or start a program, and gets no
environment.

The caps are ours: a CPU limit the kernel keeps, and a clock, a memory reading and an output count
in this process, which kills the program when one is passed.

There is no fallback. Where there is no seatbelt, `run_python` raises SandboxUnavailable.
"""

import ctypes
import os
import selectors
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Literal

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
MAX_CODE_CHARS = 20_000
POLL_SECONDS = 0.02

Ended = Literal["finished", "failed", "time", "memory", "output"]


@dataclass(frozen=True)
class SandboxLimits:
    seconds: float = 10.0  # by the clock. CPU time gets the same limit from the kernel.
    memory_bytes: int = 512_000_000
    output_bytes: int = 50_000


@dataclass(frozen=True)
class SandboxResult:
    ended: Ended
    output: str
    error: str  # what the program wrote to stderr, or which cap it passed
    refused: bool = False  # it ended on something the kernel did not allow


class SandboxUnavailable(Exception):
    """There is no sandbox here, so the program was not run."""


# Runs before the program, in the same process. A hard limit can't be raised again.
_START = """
import resource, sys
seconds = int(sys.argv.pop(1))
for name, limit in (("CPU", seconds), ("FSIZE", 0), ("CORE", 0), ("NOFILE", 32)):
    resource.setrlimit(getattr(resource, "RLIMIT_" + name), (limit, limit))
del name, limit, seconds, resource
SNAPSHOT = sys.argv[1]
exec(compile(sys.stdin.read(), "<program>", "exec"))
"""


def _quoted(path: Path) -> str:
    text = str(path)
    if any(char in text for char in '"\\\n'):
        raise SandboxUnavailable(f"a path the profile can't hold: {text!r}")
    return f'"{text}"'


def _interpreter() -> tuple[Path, Path]:
    """The Python that uv installed, and its folder: outside the project, so that being allowed to
    read it says nothing about the project's files."""
    home = Path(sys.base_prefix).resolve()
    python = (home / "bin" / f"python3.{sys.version_info.minor}").resolve()
    if not python.is_file() or not python.is_relative_to(home):
        raise SandboxUnavailable(f"no standalone Python in {home}")
    if home in Path(__file__).resolve().parents or home == Path.home() or len(home.parts) < 3:
        raise SandboxUnavailable(f"{home} holds more than Python")
    return python, home


def profile(python: Path, home: Path, snapshot: Path) -> str:
    """Everything the program may do. What is not here is refused."""
    parents = sorted({*snapshot.parents, *home.parents, *python.parents})
    return f"""(version 1)
(deny default)
(allow process-exec (literal {_quoted(python)}))
(allow file-read* (literal {_quoted(snapshot)}))
(allow file-read* (subpath {_quoted(home)}))
(allow file-read*
  (subpath "/usr/lib")
  (subpath "/System/Library")
  (subpath "/System/Volumes/Preboot/Cryptexes")
  (literal "/dev/urandom"))
; To open a file, the kernel looks up each folder above it. This gives a folder's own details,
; not the names in it. "/" is the one folder the loader has to read.
(allow file-read-metadata {" ".join(f"(literal {_quoted(p)})" for p in parents)})
(allow file-read* (literal "/"))
; "deny default" leaves these open. The first gives every other program's environment, which can
; hold passwords. The rest give the Mac's serial number, memory shared with programs outside, the
; list of mounted disks, the path of a file from its number, the login's audit record, and the
; Mac's network rules.
(deny process-info*)
(deny iokit-get-properties)
(deny syscall-unix (syscall-number
  SYS_shmget SYS_semget SYS_msgget
  SYS_getfsstat SYS_getfsstat64 SYS_fsgetpath SYS_fsgetpath_ext
  SYS_getaudit_addr
  SYS_necp_open SYS_necp_client_action SYS_necp_match_policy SYS_necp_session_open))
"""


def run_python(code: str, snapshot: bytes, limits: SandboxLimits | None = None) -> SandboxResult:
    """Run `code` with `snapshot` in a file it can only read, whose path it finds in SNAPSHOT."""
    limits = limits or SandboxLimits()
    if sys.platform != "darwin" or not os.access(SANDBOX_EXEC, os.X_OK):
        raise SandboxUnavailable("programs run only on a Mac, where the kernel can confine them")
    if len(code) > MAX_CODE_CHARS:
        raise ValueError(f"the program is longer than {MAX_CODE_CHARS} characters")
    python, home = _interpreter()
    with tempfile.TemporaryDirectory(prefix="redoubt-sandbox-") as folder:
        path = Path(folder).resolve() / "snapshot"
        path.write_bytes(snapshot)
        path.chmod(0o400)
        started = time.monotonic()
        process = subprocess.Popen(
            [
                *(SANDBOX_EXEC, "-p", profile(python, home, path)),
                # -I and -S: no site-packages, no user folder, no PYTHON* settings.
                *(str(python), "-I", "-S", "-B", "-X", "utf8", "-c", _START),
                *(str(max(1, int(limits.seconds))), str(path)),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={},
            cwd="/",
            start_new_session=True,  # no terminal to write to
        )
        with process:
            try:
                return _watch(process, code, limits, started)
            finally:
                process.kill()  # harmless if it has ended. Until then, nothing may outlive us.


def _watch(
    process: subprocess.Popen[bytes], code: str, limits: SandboxLimits, started: float
) -> SandboxResult:
    assert process.stdin is not None and process.stdout is not None and process.stderr is not None
    try:
        process.stdin.write(code.encode())
        process.stdin.close()
    except BrokenPipeError:
        pass  # it ended already; its stderr says why
    kept: dict[IO[bytes], bytearray] = {process.stdout: bytearray(), process.stderr: bytearray()}
    stopped: Ended | None = None
    with selectors.DefaultSelector() as selector:
        for stream in kept:
            selector.register(stream, selectors.EVENT_READ)
        while selector.get_map() and stopped is None:
            for key, _ in selector.select(POLL_SECONDS):
                stream = key.fileobj
                assert not isinstance(stream, int)
                chunk = os.read(key.fd, 65_536)
                if not chunk:
                    selector.unregister(stream)
                for known, text in kept.items():
                    if known is stream:
                        text += chunk
            if sum(map(len, kept.values())) > limits.output_bytes:
                stopped = "output"
            elif time.monotonic() - started > limits.seconds:
                stopped = "time"
            elif memory_of(process.pid) > limits.memory_bytes:
                stopped = "memory"
    if stopped is None:
        # Its output is closed, but it can still be running.
        try:
            process.wait(max(0.0, limits.seconds - (time.monotonic() - started)))
        except subprocess.TimeoutExpired:
            stopped = "time"
    output, error = (bytes(text).decode("utf-8", "replace") for text in kept.values())
    output = output[: limits.output_bytes]
    if stopped is not None:
        return SandboxResult(stopped, output, _CAPS[stopped])
    if process.returncode == 0:
        return SandboxResult("finished", output, error)
    if process.returncode == -24:  # SIGXCPU, on a Mac
        return SandboxResult("time", output, _CAPS["time"])
    last = error.strip().rsplit("\n", 1)[-1]
    refused = last.startswith("PermissionError") or "Operation not permitted" in last
    return SandboxResult("failed", output, last[:1_000], refused)


_CAPS = {
    "time": "the program ran for too long",
    "memory": "the program used too much memory",
    "output": "the program printed too much",
}


class _Usage(ctypes.Structure):
    """rusage_info_v0, from <sys/resource.h>."""

    _fields_ = [
        ("uuid", ctypes.c_uint8 * 16),
        *(
            (name, ctypes.c_uint64)
            for name in (
                *("user_time", "system_time", "idle_wakeups", "interrupt_wakeups", "pageins"),
                *("wired_size", "resident_size", "footprint", "started", "exited"),
            )
        ),
    ]


def memory_of(pid: int) -> int:
    """What Activity Monitor calls Memory. It counts compressed pages, which the resident size does
    not. A program that calls the kernel through C can still hide memory from it (ADR 0024). 0 once
    the process has ended."""
    usage = _Usage()
    if ctypes.CDLL("/usr/lib/libproc.dylib").proc_pid_rusage(pid, 0, ctypes.byref(usage)) != 0:
        return 0
    return int(usage.footprint)
