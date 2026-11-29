"""Deterministic zip files, shared by the worker (base package) and the API (full package).

The same entries always produce the same bytes: entries are written in sorted order, with a fixed
timestamp (1980-01-01, the earliest a zip can hold), fixed permissions, fixed creator system and
a fixed compression level, and no extra fields. Nothing about the build (time, host, user)
enters the file, so a build can be repeated and compared by hash.

Byte-for-byte equality also depends on zlib: two builds with different zlib versions can compress
differently. Builds on one image always match; the worker image pins its Python and zlib.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Mapping

ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)
FILE_MODE = 0o644
COMPRESSION_LEVEL = 9
UNIX = 3  # `create_system`: Unix, so the permission bits below are honoured


class UnsafeEntry(ValueError):
    """An entry name that could escape the folder it is unpacked into."""


def _check(name: str) -> None:
    parts = name.split("/")
    if (
        not name
        or name.startswith("/")
        or "\\" in name
        or "\x00" in name
        or any(part in ("", ".", "..") for part in parts)
    ):
        raise UnsafeEntry(name)


def build_zip(entries: Mapping[str, bytes]) -> bytes:
    """A zip of `entries` (path -> bytes). Raises `UnsafeEntry` for a path that is not plain."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED, compresslevel=COMPRESSION_LEVEL) as zf:
        for name in sorted(entries):
            _check(name)
            info = zipfile.ZipInfo(name, date_time=ZIP_EPOCH)
            info.create_system = UNIX
            info.external_attr = FILE_MODE << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(
                info,
                entries[name],
                compress_type=zipfile.ZIP_DEFLATED,
                compresslevel=COMPRESSION_LEVEL,
            )
    return buffer.getvalue()


def read_zip(body: bytes, *, max_bytes: int = 50_000_000) -> dict[str, bytes]:
    """The entries of a zip made by `build_zip`, refusing unsafe names and oversized contents."""
    out: dict[str, bytes] = {}
    total = 0
    with zipfile.ZipFile(io.BytesIO(body)) as zf:
        for info in zf.infolist():
            _check(info.filename)
            total += info.file_size
            if total > max_bytes:
                raise UnsafeEntry("package is too large")
            out[info.filename] = zf.read(info)
    return out
