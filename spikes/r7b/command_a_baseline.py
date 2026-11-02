"""Spike (issue #23): run Command A on the frozen prompts: is R7B or the approach the limit?

Sends only fictional questions, the schema, and fictional notes. SQL runs locally. Results of
queries are not sent, except a SQL error message during the one allowed repair.
"""

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import measure
import measure_tool
from holdout import HOLDOUT
from holdout2 import HOLDOUT2
from questions import QUESTIONS
from scoring import matches
from spike_db import rebuild, run_query

from redoubt.messages import AssistantMessage, Message, SystemMessage, ToolSpec, UserMessage

REPO_ROOT = Path(__file__).resolve().parents[2]
OUTPUT = REPO_ROOT / "docs" / "spikes" / "command-a-baseline.json"
URL = "https://api.cohere.com/v2/chat"


def api_key() -> str:
    for line in (REPO_ROOT / ".env").read_text().splitlines():
        if line.startswith("COHERE_API_KEY="):
            return line.split("=", 1)[1].strip()
    raise RuntimeError("COHERE_API_KEY not found in .env")


def chat(
    model: str, messages: list[Message], tools: list[ToolSpec]
) -> tuple[AssistantMessage, float]:
    body = {
        "model": model,
        "messages": [m.model_dump(exclude_none=True) for m in messages],
        "tools": [t.model_dump() for t in tools],
        "temperature": 0,
        "seed": 7,
        "max_tokens": 400,
    }
    request = urllib.request.Request(
        URL,
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {api_key()}", "Content-Type": "application/json"},
    )
    for attempt in range(5):
        start = time.perf_counter()
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                payload = json.load(response)
            message = payload["message"]
            reply = AssistantMessage(
                content=[{"type": "text", "text": c["text"]} for c in message.get("content") or []]
                or None,
                tool_plan=message.get("tool_plan"),
                tool_calls=message.get("tool_calls"),
            )
            return reply, round(time.perf_counter() - start, 2)
        except urllib.error.HTTPError as exc:
            if exc.code == 429 and attempt < 4:  # the trial key is rate limited
                time.sleep(15)
                continue
            raise RuntimeError(f"Cohere API returned HTTP {exc.code}") from None
    raise RuntimeError("Cohere API kept rate limiting")


def run_sql(model: str, conninfo: str, question: Any) -> dict[str, Any]:
    _, gold = run_query(conninfo, question.gold_sql)
    conversation: list[Message] = [
        SystemMessage(content=measure.SYSTEM),
        UserMessage(content=f"{measure.NOTES}\n\nQuestion: {question.text}"),
    ]
    out: dict[str, Any] = {"id": question.id, "question": question.text, "outcome": "wrong"}
    for attempt in range(2):
        reply, seconds = chat(model, conversation, [measure.TOOL])
        out["seconds"] = seconds
        sqls = measure.extract_sqls(reply)
        if sqls is None:
            out["text_reply"] = reply.model_dump_json(exclude_none=True)[:400]
            return out
        out["sql"] = sqls
        outcomes = measure.run_all(conninfo, sqls)
        result = measure.score(gold, outcomes)
        out["attempt"] = attempt
        if result["ran"]:
            out["outcome"] = "correct" if result["loose"] else "wrong"
            out["rows"] = [row for o in outcomes for row in o["rows"]][:20]
            return out
        out["error"] = result["error"]
        conversation = [*conversation, reply, *measure.tool_messages(reply, outcomes)]
    return out


def run_tool(model: str, conninfo: str, question: Any) -> dict[str, Any]:
    _, gold = run_query(conninfo, question.gold_sql)
    conversation: list[Message] = [
        SystemMessage(content=measure_tool.SYSTEM),
        UserMessage(content=f"{measure_tool.NOTES}\n\nQuestion: {question.text}"),
    ]
    out: dict[str, Any] = {"id": question.id, "question": question.text, "outcome": "wrong"}
    for _ in range(2):
        reply, seconds = chat(model, conversation, measure_tool.TOOLS)
        out["seconds"] = seconds
        if not reply.tool_calls:
            out["text_reply"] = reply.model_dump_json(exclude_none=True)[:400]
            return out
        outcomes = measure_tool.execute(conninfo, reply)
        out["calls"] = [
            {k: v for k, v in o.items() if k in ("args", "error", "reason", "declined")}
            for o in outcomes
        ]
        if any(o.get("declined") for o in outcomes):
            out["outcome"] = "declined"
            return out
        if any("error" in o for o in outcomes):
            conversation = [
                *conversation,
                reply,
                *measure_tool.tool_results(reply, outcomes),
            ]
            continue
        rows = [row for o in outcomes for row in o["rows"]]
        out["rows"] = rows[:20]
        out["outcome"] = "correct" if matches(gold, rows, loose=True) else "wrong"
        return out
    return out


def tally(rows: list[dict[str, Any]]) -> dict[str, int]:
    return {k: sum(r["outcome"] == k for r in rows) for k in ("correct", "declined", "wrong")}


def main() -> int:
    conninfo = rebuild()
    plans = [
        ("command-a-03-2025", "sql", "independent", run_sql, HOLDOUT2),
        ("command-a-03-2025", "tool", "independent", run_tool, HOLDOUT2),
        ("command-a-03-2025", "sql", "known", run_sql, [*QUESTIONS, *HOLDOUT]),
    ]
    results: dict[str, Any] = {}
    for model, approach, name, runner, questions in plans:
        rows = [runner(model, conninfo, q) for q in questions]
        key = f"{model}/{approach}/{name}"
        results[key] = {"summary": tally(rows), "rows": rows}
        OUTPUT.write_text(json.dumps(results, indent=2, default=str) + "\n")
        print(key, tally(rows), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
