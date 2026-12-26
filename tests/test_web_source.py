"""Rules about the page's source. The page is built by another toolchain, so these read its files.

The server's policy would stop most of what these forbid. This is the first line, not the only one.
"""

import json
import re
from pathlib import Path
from typing import get_args

from redoubt.trace import Blocked, TraceEvent

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
SOURCES = sorted((WEB / "src").rglob("*.ts*"))

# Each of these can turn text into markup, code or a request to another site.
FORBIDDEN = re.compile(
    r"dangerouslySetInnerHTML|innerHTML|outerHTML|insertAdjacentHTML|document\.write|srcDoc"
    r"|\beval\(|new Function|javascript:|<img|<iframe|<script|markdown|localStorage|sessionStorage",
    re.IGNORECASE,
)


def forbidden_in(text: str) -> list[str]:
    return FORBIDDEN.findall(text)


def test_the_page_never_renders_data_as_markup() -> None:
    assert len(SOURCES) >= 8
    for path in SOURCES:
        assert forbidden_in(path.read_text()) == [], path
    assert forbidden_in("<p dangerouslySetInnerHTML={x} />") == ["dangerouslySetInnerHTML"]


def test_every_link_goes_to_our_own_docs() -> None:
    links = [m for p in SOURCES for m in re.findall(r"href=(\S+)", p.read_text())]
    # The one in <Info> is REPO + a path from docs.json, never from data. The other skips the menu.
    assert sorted(links) == ['"#main"', "{REPO"]
    urls = [u for p in SOURCES for u in re.findall(r"https?://[^\"'`\s]+", p.read_text())]
    assert urls == ["https://github.com/aalittle/redoubt/blob/main/"]


def test_only_these_packages_and_all_pinned() -> None:
    package = json.loads((WEB / "package.json").read_text())
    assert set(package["dependencies"]) == {
        "@fontsource-variable/figtree",  # a font, so that the page asks no other site for one
        "@fontsource-variable/source-serif-4",  # the letter's, for the same reason
        "next",
        "react",
        "react-dom",
    }
    assert set(package["devDependencies"]) == {"@types/node", "@types/react", "typescript"}
    for version in [*package["dependencies"].values(), *package["devDependencies"].values()]:
        assert re.fullmatch(r"\d+\.\d+\.\d+", version), version
    locked = json.loads((WEB / "package-lock.json").read_text())["packages"]
    for name, entry in locked.items():
        if name:
            assert entry["resolved"].startswith("https://registry.npmjs.org/"), name
            assert entry["integrity"].startswith("sha512-"), name


def test_the_styles_ask_no_other_site_for_anything() -> None:
    styles = sorted((WEB / "src").rglob("*.css"))
    assert styles
    for path in styles:
        assert re.findall(r"url\(|@import|https?:", path.read_text()) == [], path


def test_no_effect_returns_a_value_by_accident() -> None:
    """React calls what an effect returns as its clean-up. `useEffect(() => x.scrollIntoView())`
    returned a promise in newer browsers, and the second question took the whole page down."""
    for path in SOURCES:
        text = re.sub(r"//.*", "", path.read_text())
        effects = re.findall(r"useEffect\(\(\) => \{\n(.*?)\n  \}, \[", text, re.DOTALL)
        assert len(effects) == len(re.findall(r"useEffect\(", text)), path  # no other form
        for effect in effects:
            assert re.findall(r"\breturn (?!\(\) =>)", effect) == [], path


# What the finance pack is about. The page must get such words from the pack (ADR 0028).
DOMAIN = re.compile(
    r"\b(?:spen[dt]|spending|categor(?:y|ies)|transactions?|merchants?|banks?|grocer(?:y|ies)"
    r"|purchases?|financ(?:e|ial)|accounts?|refunds?|transfers?|income|stores?)\b",
    re.IGNORECASE,
)


def test_the_page_has_no_words_for_what_the_data_is_about() -> None:
    """The next pack would get them too. An import rule can't see this, so it reads the source."""
    docs = json.loads((WEB / "src" / "docs.json").read_text())
    texts = {f"docs.json {name}": entry["text"] for name, entry in docs.items()}
    # How much of a model's budget is spent is the harness's own subject.
    texts["docs.json budget"] = texts["docs.json budget"].replace("has been spent", "")
    texts |= {path.name: path.read_text() for path in SOURCES}
    for name, text in texts.items():
        assert DOMAIN.findall(text) == [], name
    assert DOMAIN.findall("Every transaction has a category") == ["transaction", "category"]


def slug(heading: str) -> str:
    """The anchor GitHub gives a heading."""
    return re.sub(r"[^\w\- ]", "", heading.lower()).strip().replace(" ", "-")


def test_every_element_explained_in_the_page_links_to_a_real_heading() -> None:
    docs = json.loads((WEB / "src" / "docs.json").read_text())
    for name, entry in docs.items():
        file, _, anchor = entry["doc"].partition("#")
        text = (ROOT / file).read_text()
        headings = {slug(line.lstrip("#")) for line in text.splitlines() if line.startswith("#")}
        assert not anchor or anchor in headings, f"{name}: {entry['doc']}"
    used = {m for p in SOURCES for m in re.findall(r'about="(\w+)"', p.read_text())}
    assert used <= set(docs)

    union = get_args(TraceEvent)[0]  # TraceEvent is Annotated[A | B | ..., ...]
    types = {event.model_fields["type"].default for event in get_args(union)}
    assert len(types) >= 15 and types <= set(docs)


def test_the_strip_explains_each_promise_and_each_kind_of_refusal() -> None:
    docs = json.loads((WEB / "src" / "docs.json").read_text())
    assert {f"promise_{name}" for name in ("approval", "cloud", "blocked")} <= set(docs)
    strip = (WEB / "src" / "Strip.tsx").read_text()
    table = strip.split("const REFUSED")[1].split("};")[0]
    kinds = get_args(Blocked.model_fields["what"].annotation)
    assert set(re.findall(r"^  (\w+):", table, re.MULTILINE)) == set(kinds)


def test_the_page_never_claims_that_nothing_left_the_computer() -> None:
    """Network traffic is not recorded, so nobody could check it."""
    for path in [*SOURCES, WEB / "src" / "docs.json"]:
        text = path.read_text().lower().replace("does not say that nothing left", "")
        assert (
            re.findall(r"(?:nothing|never|no data)\W+(?:\w+\W+)?(?:left|leaves|leave)\b", text)
            == []
        ), path


def test_the_page_uses_the_links_between_traces() -> None:
    """Without these the server's links would work and nobody could follow one. This only sees that
    the code is there. Whether it does the right thing was tried by hand, in a browser."""
    talk, review, strip, trace = (
        (WEB / "src" / f"{name}.tsx").read_text() for name in ("Talk", "Review", "Strip", "Trace")
    )
    assert "{ question: text, corrections, corrects }" in talk
    assert "onFirst(run.corrects" in talk
    assert "onSteps({ id: proposal.id" in review
    assert "onRun({ id: item.id, change:" in strip
    assert "[id, tries, fresh]" in trace  # a decided change is read again


def test_each_chart_of_a_letter_has_its_numbers_in_a_table() -> None:
    figures = (ROOT / "web/src/Figures.tsx").read_text()
    for chart in ("Small", "Growing"):
        body = figures.split(f"export function {chart}(")[1].split("\n}\n")[0]
        assert "<Numbers" in body, chart


def test_the_letter_gives_an_owner_the_buttons_on_its_rows_and_paragraphs() -> None:
    letter = (WEB / "src" / "Letter.tsx").read_text()
    rows = re.findall(r"<Rows\n(.*?)/>", letter, re.DOTALL)
    assert rows and all("owner={around.owner}" in one for one in rows)
    assert "around.owner && block.ways.length > 0 && <Ways" in letter
    assert "<Taught " in letter


def test_every_old_address_and_paper_is_reached_from_the_letter() -> None:
    """The menu is gone, so a paper that the letter doesn't list can't be opened at all."""
    letter = (WEB / "src" / "Letter.tsx").read_text()
    page = (WEB / "src" / "app" / "page.tsx").read_text()
    papers = letter[letter.index("const papers = [") : letter.index("const paper = ")]
    for name in ("REVIEW", "TAUGHT", "NOTES", "LIMITS", "FILES", "STEPS"):
        assert f"name: {name}," in papers, name
    assert "...pack.screens" in papers
    assert "<nav" not in page
    moved = re.search(r"MOVED: Record<string, string> = \{(.*?)\}", page)
    assert moved is not None
    assert re.findall(r"(\w+):", moved[1]) == ["Ask", "Review", "Memory", "Agent"]


def test_an_open_review_looks_again_when_something_is_asked_for() -> None:
    letter = (WEB / "src" / "Letter.tsx").read_text()
    assert "news={changes + askedFor}" in letter and "setAskedFor((n) => n + 1)" in letter
    assert "[load, news]" in (WEB / "src" / "Review.tsx").read_text()
