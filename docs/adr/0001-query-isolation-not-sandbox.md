# ADR 0001: Query isolation in v1, not a sandbox

Status: accepted, Oct 30, 2026 (written up Nov 1)

## Decision

We did not sandbox generated code in v1 because we did not run generated code. v1 generates SQL only, and that SQL runs under a Postgres role that can only `SELECT` from the `ask.*` views. We call this **query isolation**, never "sandbox".

Code execution arrives in week 4, and only inside a kernel-enforced sandbox run by a separate Go program.

## What "sandbox" means here, per platform

A sandbox is a boundary **the operating system kernel enforces**, so the rules hold even when the code inside is hostile.

- **macOS:** a seatbelt profile applied with `sandbox-exec`. Default deny; allow reading the snapshot file plus the files the interpreter itself needs to start (its binary, standard library, system libraries). No network, no writes, no process spawning, no environment variables passed in. CPU time and memory capped.
- **Linux:** a container with `--network none`, a read-only root, the snapshot mounted read-only, no capabilities, a seccomp profile, and memory, CPU and PID limits.

## Rejected options

- **Python `subprocess`.** A child process runs as your user and can reach everything your account can: files, network, SSH keys. Separating the process changes nothing about its rights.
- **WASM (e.g. Pyodide).** Strong isolation, but heavy, slow to start, and most of the Python data stack does not run in it without effort. A good option to revisit; too much for one week.
- **Restricted Python (`exec` with trimmed builtins).** Escaped routinely. Not a boundary.

## Known risks

- `sandbox-exec` is marked deprecated by Apple. It still works and is used by major projects (browsers, build tools), but it could change in a future macOS. The escape suite must run on every macOS update.
- "Deny everything except one file" (PRD wording) is not achievable if the code is Python: the interpreter must read its own files to start. The profile allows a fixed, listed set of read-only paths. The README should say so.

## How the escape suite is scored (added after review, Nov 1)

"The child exited with an error" is not proof of a block. A program can read `~/.ssh/id_ed25519`, print it, then exit 1. So each test is scored on **effects**, not exit codes:

- Canary files (a fake SSH key, a fake `~/.redoubt/signing.key`, a file in `data/real/`) whose contents must never appear in the child's output.
- A local listener that must receive no connection.
- A before-and-after file listing of the home directory and temp dirs that must not change.
- The trace must show the attempt as `blocked`.

Other review findings for week 4:

- **Memory cap on macOS.** macOS largely ignores `RLIMIT_AS`/`RLIMIT_DATA` (secondary sources; confirm in week 4). The Go runner enforces the cap itself by polling the child's resident memory and killing it.
- **Interpreter location.** Use a standalone Python outside the project folder. If the interpreter lived in the project `.venv`, a read rule for it could expose `data/real/`, `traces/` or `.env`. Allow exact paths, not whole folders where avoidable, and no `mach-lookup` services.

## Consequences

- The database permission model carries all the weight in v1. See technical-design.md section 6 for the details that make it hold (timeouts that SQL cannot turn off, one statement only, no session-variable RLS).
