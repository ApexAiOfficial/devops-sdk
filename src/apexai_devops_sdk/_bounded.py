"""Internal: the limits that keep a hostile or broken value from becoming a surprise.

Python accepts more than the SDK's sources may say: ``json.loads`` reads
``NaN`` and turns ``1e999`` into infinity, a comparison with NaN is always
false, and an integer too large for a ``float`` or a C type raises far from
where it was read. Each helper here answers that at the edge.
"""

from __future__ import annotations

import json
import math
import os
from typing import Any, Final

MAX_SECONDS: Final = 86400.0
"""The longest time bound accepted: one day, well inside what a socket timeout can hold."""

_CHUNK_BYTES: Final = 1024 * 1024


def bounded_seconds(value: object) -> float | None:
    """``value`` as seconds above zero and at most :data:`MAX_SECONDS`, or ``None``."""

    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    # Compared before it is converted: NaN fails, and a huge integer never reaches float().
    return float(value) if 0 < value <= MAX_SECONDS else None


def finite_json(text: str) -> Any:
    """``text`` parsed as JSON; ``ValueError`` for ``NaN``, an infinity or a float that overflows.

    Integers keep their full size, so a caller range-checks one before using it.
    """

    return json.loads(text, parse_constant=_refuse_constant, parse_float=_finite_float)


def _refuse_constant(_name: str) -> float:
    raise ValueError("not a JSON number")


def _finite_float(text: str) -> float:
    number = float(text)
    if not math.isfinite(number):
        raise ValueError("a number outside the range of a float")
    return number


def read_capped(descriptor: int, limit: int) -> bytes:
    """What a regular file holds, at most ``limit + 1`` bytes: one over tells of an excess.

    Read in chunks, so the memory asked for follows the file, not the limit. A
    chunk that comes back short is the end of the file.
    """

    raw = bytearray()
    while len(raw) <= limit:
        wanted = min(limit + 1 - len(raw), _CHUNK_BYTES)
        chunk = os.read(descriptor, wanted)
        raw += chunk
        if len(chunk) < wanted:
            break
    return bytes(raw)
