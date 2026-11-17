# ADR 0007: The harness finds packs through entry points

Status: accepted, Nov 1, 2026

## Context

`redoubt db migrate` must apply each pack's migrations, and `redoubt db bootstrap` must create each pack's read role. But the harness may not import a pack (CLAUDE.md rule 1), so something has to tell it which packs exist. ADR 0005 says a pack "registers itself at startup" without saying who runs that code.

## Decision

A pack names an object in its `pyproject.toml`, under the `redoubt.packs` entry point group. The harness lists that group with `importlib.metadata.entry_points` and loads each one. An entry point is Python's standard plugin mechanism: installed metadata that maps a name to `module:object`.

```toml
[project.entry-points."redoubt.packs"]
household_finance = "household_finance.pack:DB"
```

A pack that fails to load stops the command. Skipping it would leave its tables and read role missing without saying so.

## Rejected

- **A hard-coded list in the CLI.** One import of `household_finance` in the harness, which is exactly what rule 1 forbids.
- **A config file or environment variable listing packs.** Works, but it is a second place to keep in step with what is installed, and it needs its own import-by-string code.
- **Scanning `examples/`.** Ties the harness to the repo's layout and breaks when installed as a wheel.

## Cost

The harness runs a pack's module at load time. That module is code the owner installed, so this adds no new trust. A new or renamed entry point needs `uv sync` before it is seen, which can be confusing the first time.
