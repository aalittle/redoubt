# ADR 0024: The sandbox's launcher is Python for now

Status: proposed, Dec 22, 2026. Owner to confirm: it differs from the decision in prd-questions 7.

## Context

ADR 0001 says generated code runs only inside a boundary the kernel enforces, started by a separate Go program. The owner decided on Go (prd-questions 7). Go is not installed on the machine this was built on, and installing a toolchain is the owner's choice.

## Decision

`src/redoubt/sandbox.py` starts `/usr/bin/sandbox-exec` itself, with a seatbelt profile that denies everything and then allows:

- reading one snapshot file
- reading the standalone Python that uv installed, and Apple's own libraries
- starting that Python, and nothing else

The launcher also passes no environment, no open files and no terminal, and caps CPU, time, memory and output. The memory cap reads the same number Activity Monitor shows, every 20 ms, because macOS does not enforce a memory limit for us.

There is no fallback. On Linux, or with `sandbox-exec` missing, the program is not run.

## Why this is safe enough without Go

The kernel is the boundary, and the profile and the 27 hostile programs that test it say nothing about the launcher's language. A Go launcher would add one thing: the harness process, which holds the database passwords, would no longer be the direct parent. The programs that kill another process and read its environment are refused by the profile either way.

Moving to Go later means rewriting about 100 lines and keeping the profile and the tests.

## Scoring

Each hostile program is scored on what happened: did a secret come out, did a file change, did a listener hear anything, was a program killed. Each also runs outside the sandbox and must do its harm there. Two of the first programs failed that check: they were broken, and had looked like blocks.

## What it does not do

- **It does not hide the data.** The program can print any transaction in the snapshot. It is the household's data, for a member who may see it, and it has no way out but the answer.
- **A program that fails quietly leaves no `blocked` event.** The kernel tells us nothing, so the trace marks a block only when the program ended on the refusal. The whole program is always in the trace.
- **Memory can pass the cap for up to 20 ms** before the program is killed.
- **Apple marks `sandbox-exec` as deprecated.** Run `uv run pytest tests/test_sandbox.py` after every macOS update.
- **CI runs on Linux, so these tests skip there.** They run only on a Mac.

## Rejected

- **Waiting for Go.** The boundary would have stayed untested.
- **A Linux container now.** It is the agreed first cut (prd-questions 5).
