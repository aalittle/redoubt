"""The profile cookie: which member this browser says it is. Not a login (ADR 0004).

It is signed so that only this harness can make one, and it holds no role: the role is read from
the database on every request, so a demoted owner is a viewer at once.
"""

import base64
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from hashlib import sha256
from typing import Any, cast
from uuid import UUID

LIFETIME = 12 * 60 * 60


@dataclass(frozen=True)
class Session:
    id: str
    member: UUID | None  # None until the person has chosen


def new_cookie(key: bytes, member: UUID | None) -> str:
    """A fresh random id each time, so a CSRF token from before a profile switch stops working."""
    payload = {
        "sid": secrets.token_urlsafe(18),
        "mid": None if member is None else str(member),
        "exp": int(time.time()) + LIFETIME,
    }
    # Without the "=" padding, which would make the cookie library put quotes round the value.
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"{body}.{_sign(key, body)}"


def _sign(key: bytes, body: str) -> str:
    return hmac.new(key, body.encode(), sha256).hexdigest()


def read_session(key: bytes, cookie: str | None) -> Session | None:
    """None for a cookie that is missing, forged or expired."""
    if cookie is None:
        return None
    body, _, signature = cookie.partition(".")
    # Bytes, because compare_digest raises on text that is not ASCII.
    if not hmac.compare_digest(signature.encode(), _sign(key, body).encode()):
        return None
    # Only reached for a cookie we signed, so the shape is ours.
    payload = cast(
        dict[str, Any], json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    )
    if payload["exp"] <= time.time():
        return None
    member = payload["mid"]
    return Session(payload["sid"], None if member is None else UUID(member))
