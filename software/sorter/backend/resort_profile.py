"""A resort profile: after a sorting run, one rule per part shape that went to
the exit bin, so a second run over what came out of it sorts it.

Colour does not matter and neither does the mold version: 3001, 3001a, 3001b
and a printed 3001pr0001 are one shape and go to one bin. A shape is a part
number with its suffixes taken off the way the runtime does it
(sorting_profile.base_part_ids), so the rule names the bare shape and the
runtime routes every variant of it there on its own.

The shapes are told apart by size: a large shape goes to a large bin (the
bins of the sections that hold the fewest bins), a small one to a small bin.
A shape also counts as large when it is too long for a small bin's layer,
whatever its volume — a long, thin shape (a tile) can have a small volume yet
still jam a dense layer's bin. When there are fewer large shapes than large
bins, the most frequent small shapes fill the rest. Within a size the shapes
with the most pieces come first; those past the last bin go to the exit again
for the next round.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Optional

from sorting_profile import base_part_ids

RULE_PREFIX = "resort_"

# A part whose bounding box (length x width x height, mm) is at least this big
# is large: a 2 x 2 brick (2868) is, a 1 x 4 plate (1229) is not.
LARGE_BOX_MM3 = 1800.0

def shapeOf(part_id: str) -> str:
    """The bare shape of a part number: every suffix (print, sticker,
    assembly, mold letter) taken off."""
    bases = base_part_ids(part_id)
    return bases[-1] if bases else str(part_id)


def groupByShape(parts: list[tuple[str, Optional[str], int]]) -> list[dict[str, Any]]:
    """Exited part counts per shape, most pieces first. A shape's name is the
    name of its own part number when that was seen, else of its most seen
    variant."""
    shapes: dict[str, dict[str, Any]] = {}
    # Per shape: the pieces of the variant its name was taken from, or None
    # once the shape's own part number named it.
    named_by: dict[str, Optional[int]] = {}
    for part_id, part_name, pieces in parts:
        shape = shapeOf(part_id)
        entry = shapes.setdefault(shape, {"part_id": shape, "part_name": None, "pieces": 0, "variants": {}})
        entry["pieces"] += pieces
        entry["variants"][part_id] = entry["variants"].get(part_id, 0) + pieces
        if not part_name:
            continue
        if part_id == shape:
            entry["part_name"] = part_name
            named_by[shape] = None
        elif shape not in named_by or (named_by[shape] is not None and pieces > named_by[shape]):
            entry["part_name"] = part_name
            named_by[shape] = pieces
    out = []
    for entry in shapes.values():
        entry["variants"] = [
            {"part_id": pid, "pieces": n}
            for pid, n in sorted(entry["variants"].items(), key=lambda item: (-item[1], item[0]))
        ]
        out.append(entry)
    out.sort(key=lambda e: (-e["pieces"], e["part_id"]))
    return out


def boxVolumeMm3(metadata: Optional[dict[str, Any]]) -> Optional[float]:
    """The bounding box volume of a part from its Hive metadata."""
    dims = metadata.get("dimensions") if isinstance(metadata, dict) else None
    if not isinstance(dims, dict):
        return None
    sides = [dims.get(f"bbox_{axis}_mm") for axis in "xyz"]
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 for v in sides):
        return None
    return float(sides[0] * sides[1] * sides[2])


def boxMaxDimensionMm(metadata: Optional[dict[str, Any]]) -> Optional[float]:
    """The longest single axis of a part's bounding box, in mm — what a bin's
    funnel actually constrains (irl/bin_layout.py's per-layer
    max_dimension_mm), unlike the box's volume: a long, thin part (a tile)
    can have a small volume yet still be too long for a dense layer's bin."""
    dims = metadata.get("dimensions") if isinstance(metadata, dict) else None
    if not isinstance(dims, dict):
        return None
    sides = [dims.get(f"bbox_{axis}_mm") for axis in "xyz"]
    numeric = [float(v) for v in sides if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0]
    return max(numeric) if numeric else None


_STUDS = re.compile(r"(\d+)\s*x\s*(\d+)(?:\s*x\s*(\d+))?", re.IGNORECASE)


def _studBoxMm(part_name: Optional[str]) -> Optional[tuple[float, float, float]]:
    """A guess of a part's bounding box (width, length, height, mm) from the
    stud count in its name ("Plate 2 x 4"), for a part Hive has no
    measurements of. None when the name has no stud count."""
    if not part_name:
        return None
    match = _STUDS.search(part_name)
    if match is None:
        return None
    width, length = int(match.group(1)), int(match.group(2))
    lowered = part_name.lower()
    if match.group(3):
        height = int(match.group(3)) * 9.6 + 1.6
    elif "tile" in lowered:
        height = 3.2
    elif "plate" in lowered:
        height = 4.8
    elif "brick" in lowered or "slope" in lowered or "panel" in lowered:
        height = 11.2
    else:
        height = 8.0
    return width * 8.0, length * 8.0, height


def estimateBoxMm3(part_name: Optional[str]) -> Optional[float]:
    """A guess of the bounding box volume from the stud count in a part's name
    ("Plate 2 x 4"), for a part Hive has no measurements of. None when the name
    has no stud count."""
    box = _studBoxMm(part_name)
    return box[0] * box[1] * box[2] if box else None


def estimateMaxDimensionMm(part_name: Optional[str]) -> Optional[float]:
    """The longest of the guessed box's three sides (see boxMaxDimensionMm):
    the measure a bin's funnel constrains, unlike the box's volume."""
    box = _studBoxMm(part_name)
    return max(box) if box else None


def isLarge(
    box_mm3: Optional[float],
    max_dimension_mm: Optional[float] = None,
    small_bin_limit_mm: Optional[float] = None,
) -> bool:
    """Unknown sizes count as small: a small part in a big bin is only
    wasteful, a big one in a small bin jams. A shape is also large —
    whatever its volume — when its longest axis would not fit a small bin's
    layer (``small_bin_limit_mm``, the tightest ``max_dimension_mm`` among
    the small-bin layers): a long, thin shape (a tile) can have a small
    volume yet still jam a dense layer's bin."""
    if (
        max_dimension_mm is not None
        and small_bin_limit_mm is not None
        and max_dimension_mm > small_bin_limit_mm
    ):
        return True
    return box_mm3 is not None and box_mm3 >= LARGE_BOX_MM3


def smallBinLimitMm(slots: list[dict[str, Any]]) -> Optional[float]:
    """The tightest ``max_dimension_mm`` among the small bins (the slots
    whose section holds more bins than the sections with the fewest) — what
    a shape's longest axis is checked against before it can be called small.
    None when no small-bin layer carries a limit (nothing to check against)."""
    if not slots:
        return None
    biggest = min(slot["per_section"] for slot in slots)
    limits = [
        slot.get("max_dimension_mm")
        for slot in slots
        if slot["per_section"] != biggest
        and isinstance(slot.get("max_dimension_mm"), (int, float))
        and not isinstance(slot.get("max_dimension_mm"), bool)
    ]
    return min(limits) if limits else None


def binLabel(address: tuple[int, int, int]) -> str:
    """The bin as the machine's own pages name it: layer, section, bin, from 1."""
    layer, section, bin_ = address
    return f"l{layer + 1}-s{section + 1}-b{bin_ + 1}"


# A shape with fewer pieces than this is not put in a bin by the plan: a bin
# for one or two pieces is a bin lost.
MIN_PIECES = 3


def _rank(shape: dict[str, Any]) -> tuple[float, int, str]:
    """The order shapes are given bins in: the most volume in the exit bin
    (pieces times the volume of one) first; with no volume known, the most
    pieces."""
    volume = shape.get("volume")
    return (-(volume if volume is not None else 0.0), -int(shape["pieces"]), str(shape["part_id"]))


def planPlacement(
    shapes: list[dict[str, Any]], slots: list[dict[str, Any]], min_pieces: int = 1
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Which shape goes to which bin. ``shapes`` carry ``large`` and, when
    known, ``volume`` (the exit bin's pieces of it together, in mm³); the one
    with the most comes first, else the one with the most pieces. Shapes with
    fewer than ``min_pieces`` pieces are left out of both results. ``slots``
    are the bins, each with its ``address`` and the ``per_section`` count of
    bins in its section, in the order they are given out. Large bins are the
    ones of the sections with the fewest bins.

    Large shapes take the large bins. Small shapes take the small bins, and
    when they run out of those (or there are only large bins), the large bins
    left over. A large shape never goes to a small bin. Returns (placed with
    their ``address``, shapes that got no bin)."""
    shapes = sorted((shape for shape in shapes if shape["pieces"] >= min_pieces), key=_rank)
    if not slots:
        return [], list(shapes)
    biggest = min(slot["per_section"] for slot in slots)
    large_bins = [slot for slot in slots if slot["per_section"] == biggest]
    small_bins = [slot for slot in slots if slot["per_section"] != biggest]
    large_shapes = [shape for shape in shapes if shape["large"]]
    small_shapes = [shape for shape in shapes if not shape["large"]]

    placed: list[dict[str, Any]] = []
    unplaced: list[dict[str, Any]] = []
    for shape, slot in zip(large_shapes, large_bins):
        placed.append({**shape, "address": slot["address"], "bin_class": "large"})
    unplaced.extend(large_shapes[len(large_bins):])
    free_large = large_bins[len(large_shapes):]
    for shape, slot in zip(small_shapes, small_bins + free_large):
        placed.append({**shape, "address": slot["address"], "bin_class": "small" if slot in small_bins else "large"})
    unplaced.extend(small_shapes[len(small_bins) + len(free_large):])
    placed.sort(key=_rank)
    unplaced.sort(key=_rank)
    return placed, unplaced


_RUN_NUMBER = re.compile(r"^(.*?)\s*#\s*(\d+)\s*$")


def nextRunName(name: Optional[str], taken: set[str]) -> str:
    """The name of the profile after this one: "StudSphere Run #2" becomes
    "StudSphere Run #3". A name with no number gets "#2". Counts on past
    names ``taken`` (compared ignoring case)."""
    text = (name or "").strip() or "Resort"
    match = _RUN_NUMBER.match(text)
    base, number = (match.group(1).rstrip(), int(match.group(2))) if match else (text, 1)
    lowered = {item.lower() for item in taken}
    while True:
        number += 1
        candidate = f"{base} #{number}"
        if candidate.lower() not in lowered:
            return candidate


def groupPlacements(placed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The placed shapes grouped by their bin: shapes given the same bin share
    it, and are one rule. A group is {"category", "address", "shapes"}; its
    category is named after its first shape (the one with the most volume).
    Shapes with no ``address`` are a group each. In the order of each group's
    first shape."""
    groups: list[dict[str, Any]] = []
    by_address: dict[Any, dict[str, Any]] = {}
    for shape in placed:
        address = tuple(shape["address"]) if shape.get("address") is not None else None
        group = by_address.get(address) if address is not None else None
        if group is None:
            group = {"category": f"{RULE_PREFIX}{shape['part_id']}", "address": address, "shapes": []}
            groups.append(group)
            if address is not None:
                by_address[address] = group
        group["shapes"].append(shape)
    return groups


def buildHiveDocument(placed: list[dict[str, Any]], *, name: str, description: str) -> dict[str, Any]:
    """A Hive profile document: one rule per bin, taking the part number of
    each shape in it and every variant of it that went to the exit. Colour is
    no condition. The runtime also routes variants it has not seen to the bare
    shape's rule."""
    rules = []
    for group in groupPlacements(placed):
        ids: list[str] = []
        for shape in group["shapes"]:
            for part in [shape["part_id"]] + sorted(
                v["part_id"] for v in shape.get("variants", []) if v["part_id"] != shape["part_id"]
            ):
                if part not in ids:
                    ids.append(part)
        first = group["shapes"][0]
        label = first["part_id"] if not first.get("part_name") else f"{first['part_id']} {first['part_name']}"
        if len(group["shapes"]) > 1:
            label += f" and {len(group['shapes']) - 1} more"
        rules.append(
            {
                "id": group["category"],
                "name": label,
                "match_mode": "all",
                "conditions": [{"field": "bricklink_id", "op": "in", "value": ids}],
            }
        )
    return {
        "name": name,
        "description": description,
        "default_category_id": "misc",
        "fallback_mode": {},
        "rules": rules,
    }


def parseTimestamp(value: Any) -> Optional[float]:
    """An ISO 8601 time from the sync state as epoch seconds."""
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp()
