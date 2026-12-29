"""Private report file storage. Standard library only, so it can be tested on Linux in isolation.

* The directory is created ``0700`` and every file ``0600`` (RPT-09). Files are created with the
  restrictive mode *before* any data is written, so there is no window with a wider mode.
* Names are random 128-bit hex (temporary files are ``tmp-<key>.xlsx`` until committed). The database stores only that key; no API response contains a path.
* ``FileStore`` is the seam for S3-compatible storage later: allocate, commit, discard, open, delete.
"""

from __future__ import annotations

import os
import re
import secrets
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Protocol

KEY_RE = re.compile(r"^[0-9a-f]{32}$")
CHUNK = 64 * 1024


class StorageError(Exception):
    """A storage problem; the message never contains a filesystem path."""


class FileStore(Protocol):
    def allocate(self) -> tuple[str, Path]: ...
    def commit(self, key: str) -> int: ...
    def discard(self, key: str) -> None: ...
    def open_stream(self, key: str) -> Iterator[bytes]: ...
    def size(self, key: str) -> int: ...
    def delete(self, key: str) -> bool: ...
    def exists(self, key: str) -> bool: ...


class LocalFileStore:
    def __init__(self, root: str | Path) -> None:
        self._root = Path(root)
        self._root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name != "nt":
            os.chmod(self._root, 0o700)  # mkdir's mode is masked by umask and ignored if it exists

    # ---- paths (internal only; never returned through an API)
    def _final(self, key: str) -> Path:
        if not KEY_RE.match(key):
            raise StorageError("invalid storage key")
        return self._root / f"{key}.xlsx"

    def _part(self, key: str) -> Path:
        if not KEY_RE.match(key):
            raise StorageError("invalid storage key")
        return self._root / f"tmp-{key}.xlsx"  # .xlsx suffix: the verifier (openpyxl) insists on it

    # ---- writing
    def allocate(self) -> tuple[str, Path]:
        """Reserve a new random key and an empty, owner-only temporary file to write into."""
        key = secrets.token_hex(16)
        part = self._part(key)
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
        return key, part

    def commit(self, key: str) -> int:
        part, final = self._part(key), self._final(key)
        if os.name != "nt":
            os.chmod(part, 0o600)
        os.replace(part, final)
        return final.stat().st_size

    def discard(self, key: str) -> None:
        for path in (self._part(key), self._final(key)):
            path.unlink(missing_ok=True)

    # ---- reading
    def exists(self, key: str) -> bool:
        return self._final(key).is_file()

    def size(self, key: str) -> int:
        try:
            return self._final(key).stat().st_size
        except FileNotFoundError:
            raise StorageError("file not found") from None

    def open_stream(self, key: str) -> Iterator[bytes]:
        try:
            handle = self._final(key).open("rb")
        except FileNotFoundError:
            raise StorageError("file not found") from None

        def chunks() -> Iterator[bytes]:
            with handle:
                while block := handle.read(CHUNK):
                    yield block

        return chunks()

    def delete(self, key: str) -> bool:
        path = self._final(key)
        existed = path.is_file()
        path.unlink(missing_ok=True)
        return existed

    # ---- housekeeping
    def sweep_orphans(self, known_keys: set[str], older_than_seconds: float = 3600) -> list[str]:
        """Delete files that no database row knows about (and stale temp files) once they are old."""
        removed: list[str] = []
        cutoff = time.time() - older_than_seconds
        for path in self._root.iterdir():
            if path.suffix != ".xlsx":
                continue
            temp = path.name.startswith("tmp-")
            stem = path.name[4:-5] if temp else path.stem
            if not KEY_RE.match(stem) or (not temp and stem in known_keys):
                continue
            if path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)
                removed.append(stem)
        return removed

    def mode_report(self) -> dict[str, str]:
        """Octal modes of the directory and its files (tests, runbook checks)."""
        out = {"<root>": oct(self._root.stat().st_mode & 0o777)}
        for path in sorted(self._root.iterdir()):
            out[path.name] = oct(path.stat().st_mode & 0o777)
        return out
