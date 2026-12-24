"""`redoubt evals`: run every pack's suites on throwaway databases, and print what they measured.

The harness supplies the parts that must be the same for any pack: a database of its own, a guard
against outside connections, and one table of results. A pack supplies the suites, because only it
knows what a right answer is. See docs/technical-design.md section 11a.

The household's own database is never opened. The suites get settings that name another one.
"""

import argparse
import ipaddress
import json
import os
import platform
import socket
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql

from redoubt.db.bootstrap import BootstrapError, bootstrap
from redoubt.db.migrate import MigrationError, run_migrations
from redoubt.db.packs import PackDb, discover_packs
from redoubt.db.settings import SUPERUSER, DbSettings, SettingsError, load_settings
from redoubt.injection import strip_controls
from redoubt.providers.base import ModelProvider
from redoubt.providers.local_server import add_server_options, chosen_model

PREFIX = "redoubt_eval_"
RESULTS_DIR = Path.home() / ".redoubt" / "evals"


@dataclass(frozen=True)
class Score:
    """One line of the table."""

    suite: str
    measures: str
    result: str
    goal: str = "reported only"
    passed: bool | None = None  # None: there is no goal to pass
    details: Sequence[str] = ()


@dataclass
class EvalRun:
    """What a suite is given."""

    settings: DbSettings  # the server. Its database is not for a suite to open: use `database`
    packs: Sequence[PackDb]
    traces: Path
    provider: ModelProvider | None  # None: leave out what needs a model
    data: dict[str, Any] = field(default_factory=dict[str, Any])  # saved with the scores

    @contextmanager
    def database(self) -> Generator[DbSettings]:
        """A new, empty database with every migration applied. It is dropped afterwards."""
        name = f"{PREFIX}{uuid.uuid4().hex[:12]}"
        settings = replace(self.settings, database=name)
        try:
            bootstrap(settings, self.packs)
            run_migrations(settings, self.packs)
            yield settings
        finally:
            with settings.connect(SUPERUSER, database="postgres", autocommit=True) as conn:
                conn.execute(
                    sql.SQL("drop database if exists {} with (force)").format(sql.Identifier(name))
                )


class OutsideConnection(OSError):
    """Something tried to reach another machine during the evals."""


def _is_here(address: Any) -> bool:
    if not isinstance(address, tuple):  # a path: a socket on this machine
        return True
    host = str(address[0])  # pyright: ignore[reportUnknownArgumentType]
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@contextmanager
def nothing_outside() -> Generator[list[str]]:
    """Refuse and record every connection or name lookup that leaves this machine.

    It covers Python's own sockets, so the model library and any HTTP client. It does not cover C
    code that opens its own, such as the Postgres driver, which is given a local address.
    """
    tried: list[str] = []
    connect, connect_ex = socket.socket.connect, socket.socket.connect_ex
    lookup = socket.getaddrinfo

    def check(address: Any) -> None:
        if not _is_here(address):
            tried.append(str(address))
            raise OutsideConnection(f"the evals may not reach {address}")

    def guarded_connect(self: socket.socket, address: Any) -> None:
        check(address)
        connect(self, address)

    def guarded_connect_ex(self: socket.socket, address: Any) -> int:
        check(address)
        return connect_ex(self, address)

    def guarded_lookup(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host is not None:  # None means this machine
            check((host.decode() if isinstance(host, bytes) else host,))
        return lookup(host, *args, **kwargs)

    before = os.environ.get("HF_HUB_OFFLINE")
    os.environ["HF_HUB_OFFLINE"] = "1"
    socket.socket.connect = guarded_connect
    socket.socket.connect_ex = guarded_connect_ex
    socket.getaddrinfo = guarded_lookup
    try:
        yield tried
    finally:
        socket.socket.connect, socket.socket.connect_ex = connect, connect_ex
        socket.getaddrinfo = lookup
        if before is None:
            del os.environ["HF_HUB_OFFLINE"]
        else:
            os.environ["HF_HUB_OFFLINE"] = before


def machine() -> str:
    """Speed means nothing without it (PRD metric 8)."""
    if sys.platform != "darwin":
        return f"{platform.system()} {platform.machine()}"

    def read(name: str) -> str:
        done = subprocess.run(["/usr/sbin/sysctl", "-n", name], capture_output=True, text=True)
        return done.stdout.strip()

    memory = read("hw.memsize")
    return f"{read('machdep.cpu.brand_string')}, {int(memory or 0) // 2**30} GB"


def table(scores: Sequence[Score], details: bool = True) -> str:
    lines: list[str] = []
    suite = ""
    for score in scores:
        if score.suite != suite:
            suite = score.suite
            lines += ["", suite]
        mark = {True: "pass", False: "MISS", None: "    "}[score.passed]
        lines.append(f"  {mark}  {score.measures}: {score.result}  (goal: {score.goal})")
        if details:
            lines += [f"          {strip_controls(line)}" for line in score.details]
    return "\n".join(lines[1:])


Suite = Callable[[EvalRun], Sequence[Score]]


def run_suites(
    run: EvalRun, chosen: Sequence[str] | None, say: Callable[[str], None]
) -> list[Score]:
    """Every pack's suites, in order, with nothing outside this machine in reach."""
    scores: list[Score] = []
    with nothing_outside() as tried:
        for pack in run.packs:
            for name, suite in (pack.evals or {}).items():
                if chosen and name not in chosen:
                    continue
                say(f"Running {pack.name} {name}...")
                scores += suite(run)
    scores.append(
        Score(
            "offline",
            "connections or lookups that would leave this machine",
            str(len(tried)),
            "0",
            not tried,
            tuple(tried[:10]),
        )
    )
    return scores


def configure_evals(parser: argparse.ArgumentParser) -> None:
    parser.description = (
        "Measure the agents on made-up data, in databases of their own that are dropped"
        " afterwards. Takes several minutes with the model."
    )
    parser.add_argument("--suite", action="append", help="only this one; repeat for more")
    parser.add_argument("--without-model", action="store_true", help="only what needs no model")
    add_server_options(parser)
    parser.add_argument("--save", type=Path, help="where to save the results, as JSON")
    parser.set_defaults(handler=run_evals)


def run_evals(args: argparse.Namespace) -> int:
    packs = discover_packs()
    known = [name for pack in packs for name in (pack.evals or {})]
    if unknown := sorted(set(args.suite or []) - set(known)):
        print(f"error: no suite {', '.join(unknown)}; known: {', '.join(known)}", file=sys.stderr)
        return 1
    provider: ModelProvider | None = None
    if not args.without_model:
        provider = chosen_model(args)
    started = datetime.now(UTC)
    with tempfile.TemporaryDirectory(prefix="redoubt-evals-") as folder:
        run = EvalRun(load_settings(), packs, Path(folder), provider)
        try:
            scores = run_suites(run, args.suite, print)
        except (BootstrapError, MigrationError, SettingsError, psycopg.Error, OSError) as error:
            print(f"error: the evals stopped: {strip_controls(str(error))}", file=sys.stderr)
            return 1
    print(f"\n{table(scores)}\n")
    path = args.save or RESULTS_DIR / f"{started:%Y-%m-%dT%H%M%SZ}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    saved = {
        "started": started.isoformat(),
        "machine": machine(),
        "model": None if provider is None else provider.name,
        "scores": [asdict(score) for score in scores],
        "data": run.data,
    }
    path.write_text(json.dumps(saved, indent=1, default=str) + "\n")
    missed = sum(score.passed is False for score in scores)
    print(f"{missed} goal(s) missed. Saved to {path}")
    return 1 if missed else 0
