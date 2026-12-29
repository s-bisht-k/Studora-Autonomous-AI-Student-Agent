"""RPT-09: directory 0700, files 0600, random keys, traversal-proof, no leaks in errors.

The mode assertions only mean something on POSIX; on Windows they are skipped and the same file is run
inside a Linux container by `make test-storage` (docs/gate-reports/phase-8.md records that run).
"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path

import pytest
from app.reports.storage import LocalFileStore, StorageError

posix = pytest.mark.skipif(
    os.name == "nt", reason="file modes are POSIX-only; run via make test-storage"
)


@posix
def test_directory_and_files_are_owner_only(tmp_path: Path) -> None:
    root = tmp_path / "reports"
    store = LocalFileStore(root)
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    key, part = store.allocate()
    assert stat.S_IMODE(part.stat().st_mode) == 0o600, "restrictive from the first byte"
    part.write_bytes(b"x")
    store.commit(key)
    modes = store.mode_report()
    assert modes["<root>"] == "0o700" and modes[f"{key}.xlsx"] == "0o600"


@posix
def test_existing_loose_directory_is_tightened(tmp_path: Path) -> None:
    root = tmp_path / "loose"
    root.mkdir(mode=0o755)
    LocalFileStore(root)
    assert stat.S_IMODE(root.stat().st_mode) == 0o700


def test_keys_are_random_and_unguessable(tmp_path: Path) -> None:
    store = LocalFileStore(tmp_path / "r")
    keys = {store.allocate()[0] for _ in range(50)}
    assert len(keys) == 50 and all(re.fullmatch(r"[0-9a-f]{32}", k) for k in keys)


@pytest.mark.parametrize(
    "bad", ["../etc/passwd", "..\\x", "a" * 31, "A" * 32, "", "/abs", "x/../y" + "0" * 27]
)
def test_path_traversal_keys_are_rejected(tmp_path: Path, bad: str) -> None:
    store = LocalFileStore(tmp_path / "r")
    for op in (
        store.exists,
        store.size,
        store.delete,
        store.discard,
        lambda k: list(store.open_stream(k)),
    ):
        with pytest.raises(StorageError):
            op(bad)


def test_errors_never_contain_a_path(tmp_path: Path) -> None:
    store = LocalFileStore(tmp_path / "secret-dir-name")
    with pytest.raises(StorageError) as exc:
        store.size("0" * 32)
    assert "secret-dir-name" not in str(exc.value) and str(tmp_path) not in str(exc.value)
