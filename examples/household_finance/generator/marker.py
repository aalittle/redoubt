"""The signed first line that lets an import keep `data_origin='synthetic'`.

The marker guards rule 7: real data never goes to a cloud model. So it has to stop two mistakes:
pasting a marker onto a real export, and adding real rows to a generated file. It does that by
signing a hash of the rest of the file with the per-machine key. Any change to any byte fails.

Anything that fails to verify means "treat this file as real", so errors fail closed.
"""

import hashlib
import hmac
import re
from dataclasses import dataclass
from datetime import date

from redoubt.signing import derive_key

MARKER_KEY_LABEL = "redoubt/synthetic-marker/v1"

_MARKER_LINE = re.compile(
    rb"# redoubt-synthetic-v1"
    rb" variant=(?P<variant>clean|injected)"
    rb" profile=(?P<profile>[a-z_]+)"
    rb" seed=(?P<seed>-?[0-9]+)"
    rb" today=(?P<today>[0-9]{4}-[0-9]{2}-[0-9]{2})"
    rb" body_sha256=(?P<body_sha256>[0-9a-f]{64})"
    rb" sig=(?P<sig>[0-9a-f]{64})"
)


@dataclass(frozen=True)
class Marker:
    variant: str
    profile: str
    seed: int
    today: date


@dataclass(frozen=True)
class VerifiedFile:
    """The importer must parse `body`, not the original file, so it reads what was signed."""

    marker: Marker
    body: bytes


def _signature(signed_part: bytes, master_key: bytes) -> str:
    return hmac.new(
        derive_key(master_key, MARKER_KEY_LABEL), signed_part, hashlib.sha256
    ).hexdigest()


def sign(body: bytes, marker: Marker, master_key: bytes) -> bytes:
    """Return the marker line, then `body`."""
    signed_part = (
        f"# redoubt-synthetic-v1 variant={marker.variant} profile={marker.profile}"
        f" seed={marker.seed} today={marker.today.isoformat()}"
        f" body_sha256={hashlib.sha256(body).hexdigest()}"
    ).encode()
    return signed_part + f" sig={_signature(signed_part, master_key)}\n".encode() + body


def verify(data: bytes, master_key: bytes, *, expected_profile: str) -> VerifiedFile | None:
    """Return the file's marker and body if the signature holds, otherwise None.

    `expected_profile` is required because a validly signed chequing file offered for a Visa account
    would import with every sign flipped. The caller checks `marker.variant` where it matters: the
    eval must not read an `injected` file as its clean dataset.
    """
    first_line, newline, body = data.partition(b"\n")
    match = _MARKER_LINE.fullmatch(first_line)
    if match is None or not newline:
        return None

    signed_part = first_line[: first_line.rindex(b" sig=")]
    # compare_digest takes the same time however many leading characters match, so timing does
    # not reveal how close a forged signature is. Compare with == and it would.
    if not hmac.compare_digest(_signature(signed_part, master_key).encode(), match["sig"]):
        return None
    if not hmac.compare_digest(hashlib.sha256(body).hexdigest().encode(), match["body_sha256"]):
        return None

    if match["profile"].decode() != expected_profile:
        return None

    return VerifiedFile(
        marker=Marker(
            variant=match["variant"].decode(),
            profile=match["profile"].decode(),
            seed=int(match["seed"]),
            today=date.fromisoformat(match["today"].decode()),
        ),
        body=body,
    )
