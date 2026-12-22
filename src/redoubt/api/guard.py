"""One gate in front of every request. The server listens on localhost, but any website open in
the same browser can send requests there, so each one is checked before anything else runs.

Written as one plain ASGI class rather than checks on each endpoint, so that a new endpoint can't
forget them. It refuses:

- a Host that is not exactly this server. DNS rebinding makes an attacker's name point at
  127.0.0.1, and the browser then calls it the same origin as us. The Host header still gives it
  away. (Starlette's TrustedHostMiddleware ignores the port, so it is not used.)
- a state-changing request without our own Origin, a CSRF token for this session, and a JSON body.
- an API request the browser says came from another site.

It also puts the security headers on every response, refusals included.
"""

import hmac
import json
from collections.abc import Callable
from hashlib import sha256
from uuid import UUID

from starlette.types import ASGIApp, Message, Receive, Scope, Send

SAFE_METHODS = frozenset({"GET", "HEAD"})
MAX_BODY = 30 * 1024 * 1024  # a 20 MB bank file as base64, with room for the JSON around it
COOKIE = "redoubt_session"
CSRF_HEADER = "x-csrf-token"

# `frame-ancestors` matters most here: without it a page could put this one in an invisible frame
# and trick the person into clicking Approve, with a valid Origin and token.
POLICY = (
    "default-src 'none'; script-src 'self'{hashes}; style-src 'self'; img-src 'self';"
    " font-src 'self'; connect-src 'self'; form-action 'none'; base-uri 'none';"
    " frame-ancestors 'none'"
)
HEADERS = {
    "x-frame-options": "DENY",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "cross-origin-resource-policy": "same-origin",
    "cross-origin-opener-policy": "same-origin",
    "cache-control": "no-store",  # answers about money must not stay in the browser's cache
}


def policy(script_hashes: tuple[str, ...] = ()) -> str:
    return POLICY.format(hashes="".join(f" '{value}'" for value in script_hashes))


def csrf_token(key: bytes, session: str) -> str:
    """Bound to one session: one from before a profile switch fails."""
    return hmac.new(key, session.encode(), sha256).hexdigest()


def read_cookies(header: str) -> list[str]:
    """Every value sent under our name. Browsers share cookies between all ports on localhost, so
    another local program's cookies arrive too. Python's SimpleCookie gives up on the whole header
    at the first one it can't parse, and a cookie planted under our name could come before ours."""
    pairs = (part.strip().partition("=") for part in header.split(";"))
    return [value for name, _, value in pairs if name == COOKIE]


class Guard:
    def __init__(
        self,
        app: ASGIApp,
        port: int,
        csrf_key: bytes,
        blocked: Callable[[str], None],
        log_id: UUID,
    ) -> None:
        self.log_id = log_id
        self.app = app
        self.hosts = frozenset({f"127.0.0.1:{port}", f"localhost:{port}"})
        self.origins = frozenset(f"http://{host}" for host in self.hosts)
        self.csrf_key = csrf_key
        self.blocked = blocked

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":  # no websockets: nothing here uses them
            self.blocked("a websocket was refused")
            await send({"type": "websocket.close", "code": 1008})
            return
        refusal = self.refusal(scope)
        if refusal is not None:
            status, why = refusal
            self.blocked(why)
            await _refuse(send, status, why)
            return
        await self.app(scope, receive, _with_headers(send))

    def refusal(self, scope: Scope) -> tuple[int, str] | None:
        headers: dict[str, str] = {}
        for raw_name, raw_value in scope["headers"]:
            name = raw_name.decode("latin-1").lower()
            if name in headers and name != "cookie":
                return 400, "a header was sent twice"
            joined = f"{headers[name]}; " if name in headers else ""
            headers[name] = joined + raw_value.decode("latin-1")

        if headers.get("host") not in self.hosts:
            return 421, "the Host header is not this server"
        site = headers.get("sec-fetch-site", "none")  # browsers send it; other clients may not
        if scope["path"].startswith("/api") and site not in ("same-origin", "none"):
            return 403, "the request came from another site"
        if scope["method"] in SAFE_METHODS:
            return None

        if headers.get("origin") not in self.origins:
            return 403, "the Origin header is not this server"
        given = headers.get(CSRF_HEADER, "").encode()
        if not any(
            hmac.compare_digest(given, csrf_token(self.csrf_key, cookie).encode())
            for cookie in read_cookies(headers.get("cookie", ""))
        ):
            return 403, "the CSRF token is missing or wrong; reload the page"
        if headers.get("content-type", "").split(";")[0].strip() != "application/json":
            return 415, "the body must be JSON"
        if "transfer-encoding" in headers:  # it overrides the length, so the limit would not hold
            return 411, "the request has no length"
        length = headers.get("content-length", "")
        if not length.isascii() or not length.isdigit():
            return 411, "the request has no length"
        if len(length) > 12 or int(length) > MAX_BODY:
            return 413, "the request is too large"
        return None


def _with_headers(send: Send) -> Send:
    async def wrapped(message: Message) -> None:
        if message["type"] == "http.response.start":
            have = {name.lower() for name, _ in message.get("headers", [])}
            extra = {"content-security-policy": policy(), **HEADERS}
            message["headers"] = [
                *message.get("headers", []),
                *((n.encode(), v.encode()) for n, v in extra.items() if n.encode() not in have),
            ]
        await send(message)

    return wrapped


async def _refuse(send: Send, status: int, why: str) -> None:
    body = json.dumps({"error": why}).encode()
    start: Message = {
        "type": "http.response.start",
        "status": status,
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
            (b"connection", b"close"),  # the body was not read, so don't reuse the connection
        ],
    }
    guarded = _with_headers(send)
    await guarded(start)
    await guarded({"type": "http.response.body", "body": body})
