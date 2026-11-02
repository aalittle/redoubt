import hashlib
import hmac
import stat
import threading
from concurrent.futures import ThreadPoolExecutor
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


def test_racing_first_uses_all_get_the_same_complete_key(tmp_path: Path) -> None:
    # This catches a race only sometimes, so a pass does not prove there is none.
    for round_number in range(30):
        path = tmp_path / str(round_number) / "signing.key"
        barrier = threading.Barrier(8)

        def first_use(key_path: Path = path, gate: threading.Barrier = barrier) -> bytes:
            gate.wait()
            return load_or_create_key(key_path)

        with ThreadPoolExecutor(max_workers=8) as pool:
            keys = list(pool.map(lambda _: first_use(), range(8)))
        assert len(set(keys)) == 1
        assert [item.name for item in path.parent.iterdir()] == ["signing.key"]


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
