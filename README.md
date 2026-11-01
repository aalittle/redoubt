# Redoubt

A local, privacy-first agent harness in Python. A household finance agent is the worked example. Early development: see `docs/` for the design.

## Development setup

Needs [uv](https://docs.astral.sh/uv/) and a Docker runtime.

```bash
uv sync
cp .env.example .env   # then edit the password
docker compose up -d
uv run pytest
```
