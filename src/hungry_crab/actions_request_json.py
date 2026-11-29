"""Bounded JSON decoding for the proposed fixed-pair Actions request.

This is only a raw metadata admission boundary, not semantic validation,
authorization, resource enforcement, or dispatch.
"""

from __future__ import annotations

import json
import math
from typing import Never

from .errors import UsageError

MAX_REQUEST_BYTES = 32 * 1024


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise UsageError("request JSON contains a duplicate object key")
        result[key] = value
    return result


def _reject_constant(value: str) -> Never:
    raise UsageError("request JSON contains a nonfinite number")


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise UsageError("request JSON contains a nonfinite number")
    return number


def decode_request_metadata(raw: bytes) -> dict[str, object]:
    """Admit at most 32 KiB of strict UTF-8 JSON with an object root.

    Reject duplicate keys at every depth rather than accepting last-key-wins.
    The caller must still validate the complete versioned request schema.
    """
    if len(raw) > MAX_REQUEST_BYTES:
        raise UsageError("request metadata exceeds 32 KiB")
    try:
        value = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
            parse_float=_finite_float,
        )
    except UsageError:
        raise
    except (ValueError, RecursionError) as exc:
        raise UsageError("request metadata is not valid UTF-8 JSON") from exc
    if not isinstance(value, dict):
        raise UsageError("request metadata must be a JSON object")
    return value
