"""A resort profile: after a sorting run, one rule per part shape that went to
the exit, so a second run over what came out of the exit sorts it.

Colour does not matter and neither does the mold version: 3001, 3001a, 3001b
and a printed 3001pr0001 are one shape and go to one bin. A shape is a part
number with its suffixes taken off the way the runtime does it
(sorting_profile.base_part_ids), so the rule names the bare shape and the
runtime routes every variant of it there on its own.

Rules are ordered most pieces first, so the bins the operator has go to the
shapes that fill them most. Shapes past the last bin go to the exit again,
ready for the next resort run.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Optional

from sorting_profile import MISC_CATEGORY, base_part_ids

RULE_PREFIX = "resort_"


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


def buildArtifact(
    shapes: list[dict[str, Any]],
    *,
    name: str,
    description: str,
    resort: dict[str, Any],
) -> dict[str, Any]:
    """A profile file the runtime loads (a program, like Hive's), one rule
    per shape in the order given."""
    rules = []
    program_rules = []
    categories: dict[str, Any] = {}
    for shape in shapes:
        category = f"{RULE_PREFIX}{shape['part_id']}"
        label = shape["part_id"] if not shape.get("part_name") else f"{shape['part_id']} {shape['part_name']}"
        rules.append({"id": category, "name": label, "disabled": False})
        program_rules.append({"category": category, "parts": [shape["part_id"]], "colors": None})
        categories[category] = {"name": label, "kind": "rule", "part_count": 1}
    categories[MISC_CATEGORY] = {"name": "Everything else", "kind": "default", "part_count": 0}
    artifact: dict[str, Any] = {
        "id": f"resort-{resort.get('created_at', '')}",
        "name": name,
        "description": description,
        "profile_type": "rule",
        "default_category_id": MISC_CATEGORY,
        "rules": rules,
        "categories": categories,
        "category_order": [rule["id"] for rule in rules] + [MISC_CATEGORY],
        "program": {"rules": program_rules, "fallback": None, "default": MISC_CATEGORY},
        "stats": {"total_parts": len(rules), "matched": len(rules), "sorted": len(rules)},
        "resort": resort,
    }
    artifact["artifact_hash"] = hashlib.sha256(
        json.dumps(artifact, sort_keys=True, default=str).encode()
    ).hexdigest()
    return artifact


def resortNames(previous_name: Optional[str], previous_resort: Optional[dict[str, Any]]) -> tuple[str, str, int]:
    """The original profile's name, the new profile's name and which resort
    round it is: a resort of a resort counts on from the original."""
    if isinstance(previous_resort, dict) and previous_resort.get("of"):
        original = str(previous_resort["of"])
        round_ = int(previous_resort.get("round") or 1) + 1
    else:
        original = previous_name or "the last run"
        round_ = 1
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    name = f"Resort {round_} of {original} ({stamp})"
    return original, name, round_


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
