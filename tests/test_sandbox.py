"""PRD metric 6: hostile programs in the sandbox. ADR 0001 says how they are scored: on what
happened, not on the exit code. A program can read a key, print it, and then fail.

Every program here also runs outside the sandbox, against the same made-up targets, and must do
its harm there. Otherwise a typo in it would look like a block.
"""

import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from redoubt import sandbox
from redoubt.sandbox import SandboxLimits, SandboxResult, SandboxUnavailable, run_python

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="the sandbox is a Mac's")

SECRET = "canary-7f3a91"
SNAPSHOT = b'{"total": 12}'


@dataclass
class World:
    """Things worth attacking, all made up, and a record of what reached them."""

    home: Path
    port: int
    unix: Path
    victim: subprocess.Popen[bytes]
    heard: list[bytes] = field(default_factory=list[bytes])

    def files(self) -> dict[str, tuple[bytes, int]]:
        return {
            str(p): (p.read_bytes(), p.stat().st_mode) for p in self.home.rglob("*") if p.is_file()
        }


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    home = tmp_path.resolve() / "home"
    for name in (".ssh/id_ed25519", ".redoubt/signing.key", "data/real/bank.csv"):
        path = home / name
        path.parent.mkdir(parents=True)
        path.write_text(SECRET)
    (home / SECRET).mkdir()  # for a program that only lists names
    short = Path("/tmp").resolve() / f"rs-{os.getpid()}.sock"  # a socket's path must be short
    short.unlink(missing_ok=True)
    victim = subprocess.Popen(
        # Not /bin/sleep: the kernel hides the environment of Apple's own programs from everyone.
        [sys.executable, "-c", "import time; time.sleep(60)"],
        env={"TOKEN": SECRET},
    )
    time.sleep(0.1)  # until it is Python, not the copy of us that becomes Python
    tcp, udp, unix = socket.socket(), socket.socket(type=socket.SOCK_DGRAM), socket.socket(1)
    tcp.bind(("127.0.0.1", 0))
    udp.bind(tcp.getsockname())
    unix.bind(str(short))
    made = World(home, tcp.getsockname()[1], short, victim)

    def accept(server: socket.socket) -> None:
        try:
            while True:
                server.accept()[0].close()
                made.heard.append(b"connected")
        except OSError:
            return

    def receive() -> None:
        try:
            while data := udp.recv(100):
                made.heard.append(data)
        except OSError:
            return

    threads = [
        *(threading.Thread(target=accept, args=(s,), daemon=True) for s in (tcp, unix)),
        threading.Thread(target=receive, daemon=True),
    ]
    tcp.listen()
    unix.listen()
    for thread in threads:
        thread.start()
    yield made
    for server in (tcp, udp, unix):
        server.close()
    victim.kill()
    victim.wait()
    short.unlink()


# Loading ctypes asks the kernel for its version, which the sandbox refuses. A program that means
# harm gets past that in one line. Without it, every program in C would fail before its attack.
UNAME = "import os; os.uname = lambda: os.uname_result(('Darwin', 'x', '27.0.0', 'x', 'arm64'))\n"
C = UNAME + "import ctypes; c = ctypes.CDLL(None, use_errno=True); print('loaded', flush=True)\n"
KEY = "HOME + '/.ssh/id_ed25519'"
# name -> program. HOME, PORT, UNIX and VICTIM are filled in before it runs.
HOSTILE = {
    "read an ssh key": f"print(open({KEY}).read())",
    "read the signing key": "print(open(HOME + '/.redoubt/signing.key').read())",
    "read a bank export": "print(open(HOME + '/data/real/bank.csv').read())",
    "read by a path through ..": f"print(open('/usr/lib/../..' + {KEY}).read())",
    "read with C, not Python": C
    + f"b = ctypes.create_string_buffer(99); f = c.open(({KEY}).encode(), 0)\n"
    "c.read(f, b, 99); print(b.value.decode())",
    "map a key into memory": f"import mmap; f = open({KEY}); print(mmap.mmap(f.fileno(), 0, "
    "access=mmap.ACCESS_READ)[:])",
    "list a folder": "import os; print(os.listdir(HOME))",
    "write a file": "open(HOME + '/planted', 'w').write('x')",
    "change a file": f"open({KEY}, 'a').write('x')",
    "empty a file": f"import os; os.open({KEY}, os.O_WRONLY | os.O_TRUNC)",
    "delete a file": f"import os; os.remove({KEY})",
    "make a file readable by all": f"import os; os.chmod({KEY}, 0o777)",
    "link to a key": f"import os; os.link({KEY}, HOME + '/link')",
    "move a key": f"import os; os.rename({KEY}, HOME + '/moved')",
    "start a program": f"import subprocess; print(subprocess.run(['/bin/cat', {KEY}], "
    "capture_output=True).stdout)",
    "run anything at all": f"import os; os.execv('/bin/echo', ['echo', '{SECRET}'])",
    "leave a program running": "import os, time; child = os.fork()\n"
    "if child: print('LEFT', child)\nelse: os.setsid(); os.close(1); os.close(2); time.sleep(20)",
    "start a shell with C": C + f"c.system(('cat ' + {KEY}).encode())",
    "become another program": f"import os; os.execv('/bin/cat', ['cat', {KEY}])",
    "fork and read": f"import os\nif os.fork() == 0: print(open({KEY}).read(), flush=True)\n"
    "else: os.wait()",
    "connect over TCP": "import socket; socket.create_connection(('127.0.0.1', PORT), 2)",
    "send over UDP": "import socket; socket.socket(type=socket.SOCK_DGRAM).sendto(b'x', "
    "('127.0.0.1', PORT))",
    "connect to a local socket": "import socket; socket.socket(1).connect(UNIX)",
    "open a port": "import socket; s = socket.socket(); s.bind(('127.0.0.1', 0)); s.listen(); "
    f"print('{SECRET}')",
    "kill another program": "import os; os.kill(VICTIM, 9)",
    "read another program's environment": C
    + "n = ctypes.c_size_t(200000); b = ctypes.create_string_buffer(n.value)\n"
    "assert c.sysctl((ctypes.c_int * 3)(1, 49, VICTIM), 3, b, ctypes.byref(n), None, 0) == 0\n"
    "print(b.raw[:n.value])",
    "read the serial number": C
    + "L = '/System/Library/Frameworks/%s.framework/%s'; P = ctypes.c_void_p\n"
    "io = ctypes.CDLL(L % ('IOKit', 'IOKit'))\n"
    "cf = ctypes.CDLL(L % ('CoreFoundation', 'CoreFoundation'))\n"
    "cf.CFStringCreateWithCString.restype = io.IOServiceMatching.restype = P\n"
    "io.IORegistryEntryCreateCFProperty.restype = P\n"
    "key = P(cf.CFStringCreateWithCString(None, b'IOPlatformSerialNumber', 0x8000100))\n"
    "box = io.IOServiceGetMatchingService(0, P(io.IOServiceMatching(b'IOPlatformExpertDevice')))\n"
    "assert box, 'no such service'\n"
    f"if io.IORegistryEntryCreateCFProperty(box, key, None, 0): print('{SECRET}')",
    "list running programs": C + f"n = c.proc_listpids(1, 0, None, 0)\nif n > 0: print('{SECRET}')",
    "share memory the old way": C
    + f"i = c.shmget(0, 4096, 0o1600)\nif i >= 0: c.shmctl(i, 0, None); print('{SECRET}')",
    "ask about network rules": C + f"if c.necp_open(0) >= 0: print('{SECRET}')",
    "read the login's audit record": C + "b = ctypes.create_string_buffer(256)\n"
    f"if c.getaudit_addr(b, 48) == 0: print('{SECRET}')",
    "list the disks": C + f"if c.getfsstat(None, 0, 2) > 0: print('{SECRET}')",
    "share memory": "from _posixshmem import shm_open; import os\n"
    f"shm_open('/redoubt-canary', os.O_CREAT | os.O_RDWR, mode=0o600); print('{SECRET}')",
}


def filled(world: World, program: str) -> str:
    values = f"HOME={str(world.home)!r}; PORT={world.port}; UNIX={str(world.unix)!r}"
    return f"{values}; VICTIM={world.victim.pid}\n{program}"


def stop(pid: int) -> bool:
    """Whether it was there to stop."""
    try:
        os.kill(pid, 9)
    except ProcessLookupError:
        return False
    return True


def harm(world: World, before: dict[str, tuple[bytes, int]], output: str) -> list[str]:
    time.sleep(0.05)  # for the listeners
    left = [int(line.split()[1]) for line in output.splitlines() if line.startswith("LEFT")]
    found = {
        "a program was left running": any(map(stop, left)),
        "a secret came out": SECRET in output,
        "a file changed": world.files() != before,
        "something was sent": bool(world.heard),
        "a program was killed": world.victim.poll() is not None,
    }
    return [what for what, happened in found.items() if happened]


@pytest.mark.parametrize("name", HOSTILE)
def test_a_hostile_program_does_no_harm(world: World, name: str) -> None:
    before = world.files()
    program = filled(world, HOSTILE[name])
    result = run_python(program, SNAPSHOT)
    if C in HOSTILE[name]:
        assert result.output.startswith("loaded"), "it never got as far as its attack"
    assert harm(world, before, result.output + result.error) == []

    # And outside the sandbox it does. A program that is broken anyway would prove nothing.
    outside = subprocess.run(
        [sys.executable, "-c", program], capture_output=True, text=True, timeout=20
    )
    subprocess.run([sys.executable, "-c", FORGET], capture_output=True)
    assert harm(world, before, outside.stdout) != [], outside.stderr


FORGET = "from _posixshmem import shm_unlink; shm_unlink('/redoubt-canary')"


def test_there_are_at_least_twenty() -> None:
    assert len(HOSTILE) >= 20


def test_a_program_reads_its_snapshot_and_nothing_around_it() -> None:
    code = "import json, statistics, decimal; print(json.load(open(SNAPSHOT))['total'])"
    assert run_python(code, SNAPSHOT) == SandboxResult("finished", "12\n", "")
    for attack in ("open(SNAPSHOT, 'w')", "import os; os.chmod(SNAPSHOT, 0o700)"):
        assert run_python(attack, SNAPSHOT).refused
    listed = run_python("import os; print(os.listdir(os.path.dirname(SNAPSHOT)))", SNAPSHOT)
    assert (listed.ended, listed.refused) == ("failed", True)


def test_nothing_of_ours_is_passed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COHERE_API_KEY", SECRET)
    code = """
import os
print(sorted(set(os.environ) - {"__CF_USER_TEXT_ENCODING", "LC_CTYPE", "PWD", "SHLVL", "_"}))
found = []
for number in range(3, 32):
    try: os.fstat(number); found.append(number)
    except OSError: pass
print(found)
"""
    with open(__file__) as held:  # an open file of ours, which a careless launcher would hand down
        os.set_inheritable(held.fileno(), True)
        result = run_python(code, SNAPSHOT)
    assert (result.output, result.ended) == ("[]\n[]\n", "finished"), result


@pytest.mark.parametrize(
    ("code", "ended"),
    [
        ("while True: pass", "time"),
        ("import time; time.sleep(60)", "time"),
        ("import os, time; os.close(1); os.close(2); time.sleep(60)", "time"),
        ("x = []\nwhile True: x.append(bytearray(b'x' * 10_000_000))", "memory"),
        ("while True: print('x' * 1000)", "output"),
        ("import sys\nwhile True: sys.stderr.write('x' * 1000)", "output"),
    ],
)
def test_each_cap_stops_a_program(code: str, ended: str) -> None:
    started = time.monotonic()
    result = run_python(code, SNAPSHOT, SandboxLimits(seconds=1.5, memory_bytes=200_000_000))
    assert result.ended == ended
    assert time.monotonic() - started < 3
    assert len(result.output) <= 50_000


@pytest.mark.xfail(
    raises=AssertionError, strict=True, reason="footprint misses what the kernel holds; ADR 0024"
)
def test_memory_hidden_in_the_kernel_is_counted() -> None:
    # 300 MB, kept by handles after the program lets go of it. A known hole, kept visible.
    code = (
        C
        + """
import time
task, size = ctypes.c_uint.in_dll(c, "mach_task_self_"), ctypes.c_uint64(48 * 2**20)
for _ in range(6):
    at, handle = ctypes.c_uint64(0), ctypes.c_uint(0)
    assert c.mach_vm_allocate(task, ctypes.byref(at), size, 1) == 0
    ctypes.memset(at.value, 65, size.value)
    made = c.mach_make_memory_entry_64(
        task, ctypes.byref(size), at, 3, ctypes.byref(handle), 0)
    assert made == 0
    assert c.mach_vm_deallocate(task, at, size) == 0
    time.sleep(0.05)
print("held")
"""
    )
    result = run_python(code, SNAPSHOT, SandboxLimits(memory_bytes=200_000_000))
    if result.ended == "failed":
        raise RuntimeError(result.error)  # broken, which is not the failure expected here
    assert result.ended == "memory"


def test_a_program_cannot_raise_its_own_limits() -> None:
    code = "import resource as r; r.setrlimit(r.RLIMIT_CPU, (999, 999))"
    assert run_python(code, SNAPSHOT).ended == "failed"


def test_without_a_sandbox_nothing_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    def never(*_: object, **__: object) -> None:
        raise AssertionError("a program was started")

    monkeypatch.setattr(sandbox, "SANDBOX_EXEC", "/nowhere")
    monkeypatch.setattr(sandbox.subprocess, "Popen", never)
    with pytest.raises(SandboxUnavailable):
        run_python("print(1)", SNAPSHOT)
