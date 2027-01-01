"""A bounded, read-only read of a JSON status file another process writes.

Many hosts already keep a small status document per target (a reconciler's
state file, a sidecar's last result). Reading it is the least-privileged way
to observe: one file read, no subprocess, no network, no daemon access.

:func:`read_json_status` opens the file without following a symbolic link,
requires a regular file that no one but its owner can write (and, when
``trusted_owners`` is given, owned by one of them), caps the read, and parses
one JSON object. Every failure is a closed refusal code, ``<prefix>_missing``,
``_unreadable``, ``_not_a_file``, ``_unsafe``, ``_oversized`` or
``_malformed``, and nothing the file holds is ever put into a refusal.

Every float in the document is finite: ``NaN``, ``Infinity`` and a number
too large for a float (``1e999``) are ``_malformed``, since a comparison
with one of them quietly answers the wrong way. An integer keeps its full
size, so range-check one before doing arithmetic with it.

Interpreting the document is the host's: the values that mean healthy or
broken belong to the system that writes it.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from apexai_devops_sdk._bounded import finite_json, read_capped
from apexai_devops_sdk.contract import CLOSED_WORD, ContractError

DEFAULT_MAX_BYTES: Final = 64 * 1024
MAX_PREFIX_LENGTH: Final = 52
"""So that ``<prefix>_<reason>`` stays a closed word (at most 64 characters)."""


@dataclass(frozen=True, slots=True)
class StatusRead:
    """A status document, or ``None`` and the closed reason it could not be read."""

    document: Mapping[str, Any] | None
    refusal: str = ""

    @property
    def ok(self) -> bool:
        return self.document is not None


def read_json_status(
    path: Path | str,
    *,
    prefix: str = "status",
    max_bytes: int = DEFAULT_MAX_BYTES,
    trusted_owners: Collection[int] | None = None,
) -> StatusRead:
    """One JSON object from ``path``, or a closed refusal. Never raises for the file's sake.

    A file that its group or others can write is refused ``<prefix>_unsafe``:
    anyone who can write it could forge the target's state. Pass
    ``trusted_owners`` (user ids) to also require the writer's account.
    """

    if not CLOSED_WORD.fullmatch(prefix) or len(prefix) > MAX_PREFIX_LENGTH:
        raise ContractError("prefix is not a short closed word")
    if type(max_bytes) is not int or max_bytes < 1:
        raise ContractError("max_bytes must be a positive integer")
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return StatusRead(None, f"{prefix}_missing")
    except OSError:
        return StatusRead(None, f"{prefix}_unreadable")  # a link (ELOOP), permissions, ...
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            return StatusRead(None, f"{prefix}_not_a_file")
        if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH) or (
            trusted_owners is not None and info.st_uid not in trusted_owners
        ):
            return StatusRead(None, f"{prefix}_unsafe")
        raw = read_capped(descriptor, max_bytes)
    except OSError:
        return StatusRead(None, f"{prefix}_unreadable")
    finally:
        os.close(descriptor)
    if len(raw) > max_bytes:
        return StatusRead(None, f"{prefix}_oversized")
    try:
        document = finite_json(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return StatusRead(None, f"{prefix}_malformed")
    if not isinstance(document, dict):
        return StatusRead(None, f"{prefix}_malformed")
    return StatusRead(document)
