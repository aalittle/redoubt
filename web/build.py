"""Build the web UI into web/out, which `redoubt web` serves.

Uses the Node that `pyright[nodejs]` already installs into the Python environment, so there is
nothing else to install. Needs the network the first time, to download the pinned packages.
"""

import os
import subprocess
import sys
from pathlib import Path

import nodejs_wheel

WEB = Path(__file__).resolve().parent
NODE_HOME = Path(nodejs_wheel.__file__).parent
NODE = NODE_HOME / "bin" / "node"
# The wheel's `bin/npm` is a copy of a link and can't find its own files, so call the real script.
NPM = NODE_HOME / "lib" / "node_modules" / "npm" / "bin" / "npm-cli.js"


def main() -> int:
    env = {
        **os.environ,
        "PATH": f"{NODE.parent}{os.pathsep}{os.environ['PATH']}",
        "NEXT_TELEMETRY_DISABLED": "1",
    }
    # `ci` installs exactly what package-lock.json says. No package may run its own install script.
    install = [str(NPM), "ci", "--ignore-scripts", "--no-audit", "--no-fund"]
    build = [str(WEB / "node_modules" / "next" / "dist" / "bin" / "next"), "build"]
    for name, command in (("npm ci", install), ("next build", build)):
        done = subprocess.run([str(NODE), *command], cwd=WEB, env=env, check=False)
        if done.returncode != 0:
            print(f"error: {name} failed", file=sys.stderr)
            return done.returncode
    print("Built. Start it with: uv run redoubt web")
    return 0


if __name__ == "__main__":
    sys.exit(main())
