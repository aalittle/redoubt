"""`redoubt web`: start the local server."""

import argparse
import sys
import threading
import time
from collections.abc import Sequence
from pathlib import Path

import psycopg

from redoubt.agents import AgentSpec, PackSpec, Registry, RegistryError
from redoubt.ask import choose_agent, trace_dir
from redoubt.db.audit import AuditError
from redoubt.db.command import command_connection, record_failure, require_sound_database
from redoubt.db.packs import discover_packs
from redoubt.db.settings import DbSettings, SettingsError, load_settings
from redoubt.evals import RESULTS_DIR
from redoubt.memory import MemorySetup, erase_expired, memory_setup
from redoubt.providers.mlx_local import MlxProvider
from redoubt.providers.one_thread import OneThread
from redoubt.reading import Reader
from redoubt.signing import load_or_create_key
from redoubt.surface import PackSurface, Screen

HOST = "127.0.0.1"  # not a setting, on purpose
DEFAULT_PORT = 8321
STATIC = Path(__file__).resolve().parents[3] / "web" / "out"


def configure(parser: argparse.ArgumentParser) -> None:
    parser.description = f"Serve the web UI on {HOST}. Nothing else on the network can reach it."
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.set_defaults(handler=run)


def _erase_every_hour(settings: DbSettings) -> None:
    """Expired notes go while the server runs, not only when it starts."""

    def work() -> None:
        while True:
            time.sleep(3600)
            try:
                erase_expired(settings, trace_dir())
            except (psycopg.Error, OSError) as error:
                record_failure(trace_dir(), "web", f"could not erase expired notes: {_name(error)}")

    # A daemon thread ends with the process. Each round is one transaction, so nothing is half done.
    threading.Thread(target=work, daemon=True, name="retention").start()


def _name(error: Exception) -> str:
    return type(error).__name__  # a database error's words can quote its data


def run(args: argparse.Namespace) -> int:
    # Imported here: only this command needs the web server, and the others should start fast.
    import uvicorn

    from redoubt.api.app import Services, create_app
    from redoubt.api.static import load_static

    try:
        settings = load_settings()
        with command_connection("web", trace_dir(), saves=False):
            pass  # say so now, rather than on the first click
        packs = discover_packs()
        require_sound_database("web", trace_dir(), packs)
        erase_expired(settings, trace_dir())
        registry = Registry()
        surfaces: list[PackSurface] = []
        memory = MemorySetup()
        for pack in packs:
            if pack.build is not None:
                spec = pack.build()
                registry.add_pack(spec)
                if spec.memory_types:
                    memory = memory_setup(spec)
                if spec.surface is not None:
                    surfaces.append(spec.surface)
        if len(surfaces) > 1:
            raise RegistryError("the web UI shows one pack, and several offer screens")
        key = load_or_create_key()
    except (AuditError, SettingsError, RegistryError, psycopg.Error, ValueError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    def asker() -> tuple[AgentSpec, Reader]:
        agent, _ = choose_agent(packs, None)
        if agent.reader is None:
            raise RegistryError(f"agent {agent.name} has no reader")
        return agent, agent.reader

    def shown() -> PackSpec | None:
        """Built again each time: the pack reads the names in the data when it is built."""
        for pack in packs:
            if pack.build is not None:
                spec = pack.build()
                if spec.surface is not None:
                    return spec
        return None

    def screens() -> tuple[str, Sequence[Screen]]:
        spec = shown()
        if spec is None or spec.surface is None:
            return "", ()
        return spec.name, spec.surface.every_screen()

    def asked_for() -> PackSpec:
        spec = shown()
        if spec is None:
            raise RegistryError("no pack offers screens")
        return spec

    static = load_static(STATIC) if STATIC.is_dir() else {}
    if "/" not in static:
        print("The screens are not built yet. Run: uv run python web/build.py", file=sys.stderr)
        return 1
    model = MlxProvider()
    app = create_app(
        Services(
            settings=settings,
            kinds=registry.proposal_kinds,
            surface=surfaces[0] if surfaces else PackSurface(),
            asker=asker,
            trace_root=trace_dir(),
            master_key=key,
            port=args.port,
            static=static,
            memory=memory,
            screens=screens,
            tests=RESULTS_DIR,
            local=OneThread(model),
            no_model=model.missing,
            pack=asked_for,
        )
    )
    _erase_every_hour(settings)
    print(f"Redoubt is at http://{HOST}:{args.port}  (Ctrl-C stops it)")
    print(f"Refused and failed requests are in: redoubt trace {app.log_id}  (once there are any)")
    print("The profile switcher says who you are. It is not a login.")
    # proxy_headers would let a request claim another address. The access log would put ids from
    # URLs in the terminal.
    uvicorn.run(
        app,
        host=HOST,
        port=args.port,
        log_level="warning",
        access_log=False,
        proxy_headers=False,
        server_header=False,
    )
    return 0
