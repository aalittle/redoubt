"""The built frontend, read into memory once at startup.

A request is a lookup in a fixed table, so no path in a URL can ever reach the disk.
"""

import base64
import hashlib
import mimetypes
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path


@dataclass(frozen=True)
class StaticFile:
    body: bytes
    media_type: str
    script_hashes: tuple[str, ...] = ()


class _InlineScripts(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.found: list[str] = []
        self._inside = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._inside = tag == "script" and not any(name == "src" for name, _ in attrs)
        if self._inside:
            self.found.append("")

    def handle_endtag(self, tag: str) -> None:
        self._inside = False

    def handle_data(self, data: str) -> None:
        if self._inside:
            self.found[-1] += data


def script_hashes(html: str) -> tuple[str, ...]:
    """Next.js puts small scripts inside the page. The policy names each by its hash, so exactly
    those run and anything injected does not. The other way, 'unsafe-inline', allows both."""
    parser = _InlineScripts()
    parser.feed(html)
    digests = (hashlib.sha256(script.encode()).digest() for script in parser.found)
    return tuple(sorted({f"sha256-{base64.b64encode(d).decode()}" for d in digests}))


def load_static(root: Path) -> dict[str, StaticFile]:
    files: dict[str, StaticFile] = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        body = path.read_bytes()
        media = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        hashes = script_hashes(body.decode()) if media == "text/html" else ()
        url = "/" + path.relative_to(root).as_posix()
        files[url] = StaticFile(body, media, hashes)
    if "/index.html" in files:
        files["/"] = files["/index.html"]
    return files
