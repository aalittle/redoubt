import hashlib
import hmac
import stat
from pathlib import Path

import pytest

from redoubt.signing import KEY_BYTES, derive_key, load_or_create_key


def test_key_is_created_once_with_owner_only_access(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "signing.key"
    key = load_or_create_key(path)

    assert len(key) == KEY_BYTES
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert load_or_create_key(path) == key


def test_two_machines_get_different_keys(tmp_path: Path) -> None:
    assert load_or_create_key(tmp_path / "a.key") != load_or_create_key(tmp_path / "b.key")


def test_key_readable_by_others_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "signing.key"
    load_or_create_key(path)
    path.chmod(0o644)
    with pytest.raises(ValueError, match="readable by other users"):
        load_or_create_key(path)


def test_key_of_wrong_length_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "signing.key"
    path.write_bytes(b"short")
    path.chmod(0o600)
    with pytest.raises(ValueError, match="should hold 32 bytes"):
        load_or_create_key(path)


def test_derived_keys_are_separate_per_label_and_are_not_the_master() -> None:
    master = bytes(range(32))
    assert derive_key(master, "a") != derive_key(master, "b")
    assert derive_key(master, "a") != master
    # Pinned to the HKDF-Expand definition, so changing the derivation invalidates this test.
    assert derive_key(master, "a") == hmac.new(master, b"a\x01", hashlib.sha256).digest()
