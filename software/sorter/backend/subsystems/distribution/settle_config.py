"""How long the chute waits after a drop before it may move again, set while the
machine runs (Settings > Tuning > Chute settle wait).

A dropped piece still falls through the chute, the funnel and the layer doors
for a while; moving the chute or a door before it is clear stalls the chute or
sends the piece to the wrong bin. One wait applies to every piece unless its
layer, or the open bottom, has its own. Kept in machine.toml's [chute_settle]
and read again every couple of seconds, so a saved change applies to the next
piece with no restart.
"""

from __future__ import annotations

import time
from typing import Any, Optional

import machine_toml

SECTION = "chute_settle"
DEFAULT_SETTLE_MS = 2000
MIN_SETTLE_MS = 300
MAX_SETTLE_MS = 6000
# Layer fields offered on the page when the layout cannot be read.
FALLBACK_LAYER_COUNT = 5
_RELOAD_S = 2.0

_cache: dict[str, Any] = {}
_loaded_at = -1e9


def _layerKey(layer_number: int) -> str:
    return f"layer_{layer_number}_settle_ms"


def layerCount() -> int:
    try:
        from irl.bin_layout import getBinLayout

        count = len(getattr(getBinLayout(), "layers", []) or [])
        return count if count > 0 else FALLBACK_LAYER_COUNT
    except Exception:
        return FALLBACK_LAYER_COUNT


def fieldMeta(layer_count: Optional[int] = None) -> list[dict[str, Any]]:
    count = layer_count if layer_count is not None else layerCount()
    fields: list[dict[str, Any]] = [
        {
            "section": "All pieces",
            "key": "settle_ms",
            "label": "Settle wait (ms)",
            "type": "int",
            "default": DEFAULT_SETTLE_MS,
            "description": (
                "After a piece drops into the chute, the chute and the layer doors stay still this "
                f"long so it can fall clear of the funnel before the next move. {MIN_SETTLE_MS} to "
                f"{MAX_SETTLE_MS} ms; used for every piece unless its layer below has its own."
            ),
        }
    ]
    for number in range(1, count + 1):
        fields.append(
            {
                "section": "Per layer",
                "key": _layerKey(number),
                "label": f"Layer {number} (ms)",
                "type": "int",
                "default": 0,
                "description": (
                    f"The wait for a piece going to a bin on layer {number} (1 = top), including the "
                    "exit bin when it is on this layer. 0 = the settle wait above."
                ),
            }
        )
    fields.append(
        {
            "section": "Per layer",
            "key": "bottom_settle_ms",
            "label": "Open bottom (ms)",
            "type": "int",
            "default": 0,
            "description": (
                "The wait for a piece with no bin that falls through every open door to the bottom. "
                "0 = the settle wait above."
            ),
        }
    )
    return fields


def _defaults() -> dict[str, int]:
    return {f["key"]: int(f["default"]) for f in fieldMeta(8)}


def read() -> dict[str, int]:
    """The saved values over the defaults (every layer up to 8 has a key)."""
    out = _defaults()
    try:
        section = machine_toml.read().get(SECTION)
    except Exception:
        section = None
    if isinstance(section, dict):
        for key, value in section.items():
            if key in out and isinstance(value, int) and not isinstance(value, bool):
                out[key] = value
    return out


def validate(updates: dict[str, Any]) -> dict[str, int]:
    """The known keys of ``updates`` as ints, or ValueError naming the bad one."""
    known = _defaults()
    clean: dict[str, int] = {}
    for key, value in updates.items():
        if key not in known:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value:
            raise ValueError(f"{key} must be a whole number of milliseconds")
        value = int(value)
        zero_allowed = key != "settle_ms"
        if (value != 0 or not zero_allowed) and not (MIN_SETTLE_MS <= value <= MAX_SETTLE_MS):
            raise ValueError(
                f"{key} must be between {MIN_SETTLE_MS} and {MAX_SETTLE_MS} ms"
                + (" (or 0 for the settle wait)" if zero_allowed else "")
            )
        clean[key] = value
    return clean


def save(updates: dict[str, Any]) -> dict[str, int]:
    global _loaded_at
    clean = validate(updates)
    with machine_toml.edit() as config:
        existing = config.get(SECTION)
        base = dict(existing) if isinstance(existing, dict) else {}
        base.update(clean)
        config[SECTION] = base
    _loaded_at = -1e9
    return read()


def _current() -> dict[str, int]:
    global _cache, _loaded_at
    now = time.monotonic()
    if now - _loaded_at >= _RELOAD_S or not _cache:
        _cache = read()
        _loaded_at = now
    return _cache


def settleMsFor(drop_layer_index: Optional[int], layer_count: Optional[int]) -> int:
    """The wait for a piece dropped toward ``drop_layer_index`` (0 = top
    layer; ``layer_count`` or more = the open bottom; None = not known)."""
    values = _current()
    base = values.get("settle_ms", DEFAULT_SETTLE_MS)
    if not isinstance(base, int) or base < MIN_SETTLE_MS:
        base = DEFAULT_SETTLE_MS
    if drop_layer_index is None or drop_layer_index < 0:
        return base
    if layer_count is not None and drop_layer_index >= layer_count:
        own = values.get("bottom_settle_ms", 0)
    else:
        own = values.get(_layerKey(drop_layer_index + 1), 0)
    return own if isinstance(own, int) and own >= MIN_SETTLE_MS else base
