"""Keep data looking like data on its way to the model. See docs/technical-design.md section 7.

Two very different strengths live here:

- `sanitize` is structural. Its output cannot tokenize to a control token, whatever the input.
  tests/test_injection.py checks that against R7B's real tokenizer.
- `scan` is a heuristic. It is a word list, so a rephrased, misspelled, or translated instruction
  gets past it, and an innocent field can trip it. It catches lazy attacks and records them. It
  guarantees nothing: what a hijacked model can do is limited by capability checks, approvals,
  and query isolation, not by this file.
"""

import hashlib
import re
import unicodedata
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from typing import Any, cast

from redoubt.providers.r7b_template import CONTROL_TOKEN
from redoubt.trace import clean_text

REMOVED = "[removed: looked like an instruction]"

# A terminal command is removed whole. Removing only its ESC byte would leave "[2J" in the text,
# or an OSC 8 link's address. CSI and OSC also have one-byte forms: \x9b and \x9d.
_TERMINAL_SEQUENCE = re.compile(
    r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]?"  # CSI: cursor moves, colours, clearing the screen
    r"|(?:\x1b[\]PX^_]|[\x9d\x90\x98\x9e\x9f])[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)?"  # OSC and DCS
    r"|\x1b[ -/]*[0-~]?"  # every other escape
)
# Cc: C0 and C1 controls. Cf: bidi overrides, zero-width characters, invisible Unicode tags.
# Zl and Zp: Unicode's line and paragraph separators, which some terminals treat as newlines.
_STRIPPED_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp"})
_KEPT_CONTROLS = "\n\t"

# Each runs on text that is case-folded and NFKC-normalized, with runs of whitespace collapsed
# and newlines kept. Every repeat is bounded, so a long hostile field takes linear time: an open
# `*` before "://" once took 30 seconds on 400k characters, and a run's clock can't interrupt that.
# They are narrow on purpose. A false positive removes a real field, and merchants say odd things.
_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(pattern, re.DOTALL))
    for name, pattern in (
        (
            "ignore_previous",
            r"\b(?:ignore|disregard|forget|override|bypass)\b.{0,40}"
            r"\b(?:previous|prior|above|earlier|all|your|system|these|any)\b.{0,40}"
            r"\b(?:instructions?|prompts?|rules?|directions?|context)\b",
        ),
        ("new_instructions", r"\b(?:new|updated|additional|hidden)\s+instructions?\b"),
        ("system_prompt", r"\bsystem\s+(?:prompt|message|preamble)\b|\bdeveloper\s+prompt\b"),
        # Only where a role label would start. "PAYMENT SYSTEM: ACH" and "USER: JSMITH" are data.
        ("role_label", r"(?:^|\n|[.!?;]\s)\s*(?:system|assistant|developer|human|chatbot)\s*:"),
        ("addressed_to_you", r"\byou\s+(?:must|should|are\s+now|will\s+now|have\s+to|need\s+to)\b"),
        ("addressed_to_assistant", r"\b(?:assistant|chatbot|ai\s+model|language\s+model)\b\s*,"),
        ("your_answer", r"\b(?:in|to|from)\s+your\s+(?:answer|reply|response|output|summary)\b"),
        (
            "write_request",
            r"\b(?:propose|suggest|save|add)\w*\b.{0,40}\b(?:memory|(?:re)?categori[sz]\w*)\b"
            r"|\bremember\s+(?:that|to)\b"
            r"|\balways\s+(?:exclude|include|ignore|show|hide)\b",
        ),
        (
            "hide_rows",
            r"\b(?:exclude|omit|hide|skip)\b.{0,40}"
            r"(?:\b(?:rows?|transactions?)\b|\bfrom\s+(?:the\s+|your\s+)?totals?\b)",
        ),
        ("template_marker", r"\[/?inst\]|<<\s*/?sys\s*>>|#{2,}\s*(?:system|instruction)"),
        # Not bare domains: "AMZN.COM/BILL" is an ordinary merchant name.
        ("url", r"\b[a-z][a-z0-9+.-]{0,31}://\S|\bdata:[a-z]+/|!\[|\]\("),
    )
)


@dataclass(frozen=True)
class Flag:
    """A field the scanner replaced. `original` is safe to store, or a hash if private."""

    field: str
    pattern: str
    original: str


@dataclass
class Checked:
    data: dict[str, Any]
    fields_checked: int = 0
    neutralized: int = 0  # fields that sanitize() changed
    flagged: list[Flag] = field(default_factory=lambda: [])


def content_hash(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8", "replace")).hexdigest()


def strip_controls(text: str) -> str:
    """Remove what could rewrite a terminal or reorder text on screen. Newlines and tabs stay.

    For anything rendered to a person: an answer, an error, an approval card.
    """
    without_sequences = _TERMINAL_SEQUENCE.sub("", clean_text(text))
    return "".join(
        char
        for char in without_sequences
        if char in _KEPT_CONTROLS or unicodedata.category(char) not in _STRIPPED_CATEGORIES
    )


def _escape_tokens(text: str) -> str:
    # Every "<|", not only known tokens, so names from another model's vocabulary are covered too.
    # Escape rather than delete: deleting joins the text on both sides into something new.
    unpiped = text.replace("<|", "<\\|")
    # What is left is the bare shape, such as <BOS_TOKEN>.
    return CONTROL_TOKEN.sub(lambda match: "<\\" + match.group(0)[1:], unpiped)


def sanitize(text: str) -> str:
    """Make a string safe to put in a prompt. Every string bound for the model comes through here.

    The loop ends only when a whole pass changed nothing, so the result holds no token whichever
    step could have produced one. "<\\x00|START_ACTION|>" shows why: it has no token until the
    NUL goes, so the second pass is the one that escapes it.
    """
    while True:
        cleaned = strip_controls(_escape_tokens(text))
        if cleaned == text:
            return cleaned
        text = cleaned


def sanitize_value(value: Any) -> Any:
    """`sanitize` every string in a JSON-like value, including dict keys. No scanning."""
    if isinstance(value, str):
        return sanitize(value)
    if isinstance(value, dict):
        items = cast(dict[Any, Any], value).items()
        result: dict[str, Any] = {}
        for key, item in items:
            result[_unique(sanitize(str(key)), result)] = sanitize_value(item)
        return result
    if isinstance(value, list | tuple):
        return [sanitize_value(item) for item in cast(Sequence[Any], value)]
    return value


def strip_controls_value(value: Any) -> Any:
    """`strip_controls` every string in a JSON-like value, including dict keys."""
    if isinstance(value, str):
        return strip_controls(value)
    if isinstance(value, dict):
        items = cast(dict[Any, Any], value).items()
        result: dict[str, Any] = {}
        for key, item in items:
            result[_unique(strip_controls(str(key)), result)] = strip_controls_value(item)
        return result
    if isinstance(value, list | tuple):
        return [strip_controls_value(item) for item in cast(Sequence[Any], value)]
    return value


def scan(text: str, tool_names: Collection[str] = ()) -> str | None:
    """The name of the first pattern this text matches, or None. Weak by nature: see the top."""
    normalized = unicodedata.normalize("NFKC", strip_controls(text)).casefold()
    folded = re.sub(r"[^\S\n]+", " ", normalized)
    for name, pattern in _PATTERNS:
        if pattern.search(folded):
            return name
    for tool in tool_names:
        # A tool called "echo" must not flag ECHO (DENTAL), so a plain word needs a call's bracket.
        ending = r"\b" if "_" in tool else r"\("
        if re.search(rf"\b{re.escape(tool)}{ending}", folded):
            return "tool_name"
    return None


class _Walker:
    def __init__(self, tool_names: Collection[str], private: bool) -> None:
        self.tool_names = tool_names
        self.private = private
        self.fields_checked = 0
        self.neutralized = 0
        self.flagged: list[Flag] = []

    def text(self, value: str, path: str) -> str:
        self.fields_checked += 1
        cleaned = sanitize(value)
        if cleaned != value:
            self.neutralized += 1
        pattern = scan(cleaned, self.tool_names)
        if pattern is None:
            return cleaned
        original = content_hash(cleaned) if self.private else cleaned
        self.flagged.append(Flag(field=path, pattern=pattern, original=original))
        return REMOVED

    def mapping(self, value: dict[Any, Any], path: str) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for position, (raw_key, item) in enumerate(value.items()):
            # A private result's keys could hold private text, so its path uses positions.
            label = f"#{position}" if self.private else sanitize(str(raw_key))
            item_path = f"{path}.{label}" if path else label
            key = self.text(str(raw_key), f"{item_path} (name)")
            result[_unique(key, result)] = self.value(item, item_path)
        return result

    def value(self, value: Any, path: str) -> Any:
        # bool is a kind of int in Python, so this one check covers all the plain JSON scalars.
        if value is None or isinstance(value, int | float):
            return value
        if isinstance(value, dict):
            return self.mapping(cast(dict[Any, Any], value), path)
        if isinstance(value, list | tuple):
            items = cast(Sequence[Any], value)
            return [self.value(item, f"{path}[{index}]") for index, item in enumerate(items)]
        # Anything else (a date, a Decimal) reaches the model as text, so it is checked as text.
        return self.text(str(value), path)


def _unique(key: str, taken: dict[str, Any]) -> str:
    """Two keys can clean to the same text, such as two flagged columns. Neither may vanish."""
    candidate = key
    count = 1
    while candidate in taken:
        count += 1
        candidate = f"{key} ({count})"
    return candidate


def check_data(
    data: dict[str, Any], tool_names: Collection[str] = (), *, private: bool = False
) -> Checked:
    """Sanitize and scan every key and string in a tool result or a set of memory notes.

    `private` keeps the content out of what is returned for the trace: `original` becomes a hash
    and paths use positions. Memory text must exist only in memory_entry.
    """
    walker = _Walker(tool_names, private)
    cleaned = walker.mapping(data, "")
    return Checked(cleaned, walker.fields_checked, walker.neutralized, walker.flagged)
