from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from typing import Any


def fingerprint_redeem_codes(value: Any) -> str:
    """Return a stable fingerprint for the native engine's current code set."""

    codes = _normalize_codes(value)
    payload = json.dumps(codes, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _normalize_codes(value: Any) -> list[str]:
    if isinstance(value, str):
        candidates: Iterable[Any] = value.split()
    elif isinstance(value, (list, tuple, set, frozenset)):
        candidates = value
    elif value is None:
        candidates = ()
    else:
        candidates = (value,)

    return sorted(
        {
            str(candidate).strip()
            for candidate in candidates
            if str(candidate).strip()
        }
    )
