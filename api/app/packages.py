"""The full package: the base package plus the diagram files and the chosen estimate's CSV.

The base package (built by the worker, deterministic) is read back, checked against the hash the
worker reported, and its entries are copied unchanged. The API adds:

- `diagram/architecture.drawio` and `diagram/architecture.svg`, when the passed diagram has them;
- `estimate/estimate-v<n>-e<k>.csv`: the estimate the consultant chose, where `k` is its position
  among the version's estimates. The estimate is named in the package this way, so a reader can
  tell which of several estimates it holds.

Entry names are built from numbers only. Project and customer names never appear in a name.

The result is cached under a key made of the estimate id and the diagram id, so the same inputs
reuse the stored zip, and a changed estimate or a new diagram builds a new one.
"""

import hashlib
import uuid
from dataclasses import dataclass

from lusiform_common.packaging import UnsafeEntry, build_zip, read_zip

from app.artifacts import ArtifactStore, ArtifactUnavailable

DIAGRAM_DRAWIO = "diagram/architecture.drawio"
DIAGRAM_SVG = "diagram/architecture.svg"


class PackageProblem(Exception):  # noqa: N818 - domain name
    """The stored base package cannot be used. The message is safe to show."""


@dataclass(frozen=True, slots=True)
class BuiltPackage:
    key: str
    sha256: str
    size_bytes: int
    built: bool  # False when an existing zip was reused


def estimate_entry_name(version_number: int, estimate_number: int) -> str:
    return f"estimate/estimate-v{version_number}-e{estimate_number}.csv"


def full_package_key(prefix: str, estimate_id: uuid.UUID, diagram_id: uuid.UUID | None) -> str:
    """Identifiers only: the same estimate and diagram always map to the same key."""
    return f"{prefix}packages/full-{estimate_id}-{diagram_id or 'nodiagram'}.zip"


def build_full_package(
    store: ArtifactStore,
    partner_id: uuid.UUID,
    *,
    base_key: str,
    base_sha256: str,
    version_number: int,
    estimate_number: int,
    estimate_csv: str,
    diagram_files: dict[str, str | None],
    target_key: str,
    existing_sha256: str | None = None,
) -> BuiltPackage:
    """Build the full package and store it at `target_key`.

    `diagram_files` maps an entry name to the S3 key of that diagram file (or None). When
    `existing_sha256` is given and the stored object still has that hash, it is reused.
    """
    if existing_sha256 is not None:
        try:
            current = store.read(partner_id, target_key)
        except ArtifactUnavailable:
            current = None
        if current is not None and hashlib.sha256(current).hexdigest() == existing_sha256:
            return BuiltPackage(target_key, existing_sha256, len(current), built=False)

    base = store.read(partner_id, base_key)
    if hashlib.sha256(base).hexdigest() != base_sha256:
        raise PackageProblem("The stored base package does not match its recorded hash.")
    try:
        entries = read_zip(base)
        for name, key in diagram_files.items():
            if key:
                entries[name] = store.read(partner_id, key)
        entries[estimate_entry_name(version_number, estimate_number)] = estimate_csv.encode("utf-8")
        body = build_zip(entries)
    except (UnsafeEntry, OSError, ValueError) as exc:
        raise PackageProblem("The package could not be assembled.") from exc
    store.write(partner_id, target_key, body, "application/zip")
    return BuiltPackage(target_key, hashlib.sha256(body).hexdigest(), len(body), built=True)
