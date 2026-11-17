"""The per-machine signing key (technical-design section 5).

32 random bytes in `~/.redoubt/signing.key`, created on first use with mode 600. Each use of the
key gets its own subkey, so a value signed for one purpose can never verify for another.
"""

import contextlib
import hashlib
import hmac
import os
import secrets
import stat
from pathlib import Path

KEY_BYTES = 32


def default_key_path() -> Path:
    return Path.home() / ".redoubt" / "signing.key"


def load_or_create_key(path: Path | None = None) -> bytes:
    """Return the signing key, creating it if it does not exist yet.

    Raises ValueError if the file has the wrong length or other users can read it.
    """
    key_path = path if path is not None else default_key_path()
    key_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not key_path.exists():
        _create_key(key_path)

    mode = stat.S_IMODE(key_path.stat().st_mode)
    if mode & 0o077:
        raise ValueError(f"{key_path} is readable by other users (mode {mode:o}); use chmod 600")
    key = key_path.read_bytes()
    if len(key) != KEY_BYTES:
        raise ValueError(f"{key_path} should hold {KEY_BYTES} bytes, found {len(key)}")
    return key


def _create_key(key_path: Path) -> None:
    """Write the whole key to a temporary file, then link it into place.

    os.link is atomic and fails if the target exists. So a reader never sees a half-written key, a
    crash cannot leave an empty one, and when two processes race they both end up with the winner's.
    """
    temp_path = key_path.with_name(f"{key_path.name}.{secrets.token_hex(8)}.tmp")
    fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as key_file:
            key_file.write(secrets.token_bytes(KEY_BYTES))
        with contextlib.suppress(FileExistsError):
            os.link(temp_path, key_path)
    finally:
        temp_path.unlink()


def derive_key(master: bytes, label: str) -> bytes:
    """Derive a subkey for one purpose: HKDF-Expand (RFC 5869) with a single block.

    The Extract step of HKDF is skipped because `master` is already uniformly random.
    """
    return hmac.new(master, label.encode() + b"\x01", hashlib.sha256).digest()
