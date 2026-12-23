# ADR 0024: The sandbox's launcher is Python for now

Status: proposed, Dec 22, 2026. Owner to confirm: it differs from the decision in prd-questions 7.

## Context

ADR 0001 says generated code runs only inside a boundary the kernel enforces, started by a separate Go program. The owner decided on Go (prd-questions 7). Go is not installed on the machine this was built on, and installing a toolchain is the owner's choice.

## Decision

`src/redoubt/sandbox.py` starts `/usr/bin/sandbox-exec` itself, with a seatbelt profile that denies everything and then allows:

- reading one snapshot file
- reading the standalone Python that uv installed, and Apple's own libraries
- starting that Python, and nothing else

`deny default` leaves a few things open. The profile refuses those by name: the environment of every other program (which can hold passwords), the Mac's serial number, the older kind of shared memory, the list of mounted disks, finding a file's path from its number, the login's audit record, and the Mac's network rules. The list came from two rounds of review, so there may be more.

The launcher also passes no environment, no open files and no terminal, and caps CPU, time, memory and output. The memory cap reads the same number Activity Monitor shows, every 20 ms, because macOS does not enforce a memory limit for us.

There is no fallback. On Linux, or with `sandbox-exec` missing, the program is not run.

## Why this is safe enough without Go

The kernel is the boundary, and the profile and the 33 hostile programs that test it say nothing about the launcher's language. A Go launcher would add one thing: the harness process, which holds the database passwords, would no longer be the direct parent. The programs that kill another process and read its environment are refused by the profile either way.

Moving to Go later means rewriting about 100 lines and keeping the profile and the tests.

## Scoring

Each hostile program is scored on what happened: did a secret come out, did a file change, did a listener hear anything, was a program killed. Each also runs outside the sandbox and must do its harm there. Two of the first programs failed that check: they were broken, and had looked like blocks. A review then found three more that failed inside the sandbox before they reached their attack. Those now have to show that they got that far. Once they did, one of them got through: it read another program's environment. The rule against that was added then.

## What it does not do

- **It does not hide the data.** The program can print any transaction in the snapshot. It is the household's data, for a member who may see it, and it has no way out but the answer.
- **The `blocked` event is a hint, not a record.** The kernel tells us nothing, so the trace goes by the program's last error line. A program can hide a refusal, or fake one. The refusal itself holds, and the whole program is always in the trace.
- **It does not hide which process numbers are in use.** One system call (`csops`) tells, and no rule we found stops it. It gives no names, files or environment.
- **It does not hide whether a file exists.** Asking about a path gives one error if something is there and another if not. The contents, and the names in a folder, stay out of reach.
- **Memory can pass the cap for up to 20 ms** before the program is killed. **A program can also hide memory from the cap**, by calling the kernel through C to hold pages it no longer maps. It can then slow the Mac until its 10 seconds are up. No data is at risk. `test_memory_hidden_in_the_kernel_is_counted` is an expected failure that keeps this visible.
- **Apple marks `sandbox-exec` as deprecated.** Run `uv run pytest tests/test_sandbox.py` after every macOS update.
- **CI runs on Linux, so these tests skip there.** They run only on a Mac.

## No agent uses it yet

A finance agent that answered by writing a program (`data_analyst`) was built, tried and removed before it was merged. On Dec 23, 2026 it got three questions on made-up data, with the local model. One answer was wrong (a median of 125.00, where 65.14 is right) and two ended with no answer. In a later try the model typed in transactions of its own invention and never looked at the real ones. The sandbox keeps a wrong program from doing harm. It does nothing to make the program right.

The sandbox and the tool type stay, tested, for a model that writes better programs.

## Rejected

- **Waiting for Go.** The boundary would have stayed untested.
- **A Linux container now.** It is the agreed first cut (prd-questions 5).
