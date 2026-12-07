"""A resort profile takes the pieces that went to the exit since the running
profile was put in place, one rule per shape (colour and mold version do not
matter), the shapes with the most pieces first."""

from __future__ import annotations

import pytest

import piece_records
from resort_profile import buildArtifact, groupByShape, resortNames, shapeOf
from sorting_profile import MISC_CATEGORY, ProfileRouter

NOW = 1_760_000_000.0


@pytest.fixture(autouse=True)
def _db(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCAL_STATE_DB_PATH", str(tmp_path / "local_state.sqlite"))


def _record(uuid: str, part_id, *, at: float = NOW + 10, bin_=None, status="classified", dead=False, color="11"):
    piece_records.recordPiece(
        {
            "uuid": uuid,
            "created_at": at,
            "distributed_at": at + 5,
            "classification_status": status,
            "part_id": part_id,
            "part_name": f"name of {part_id}" if part_id else None,
            "color_id": color,
            "destination_bin": bin_,
            "dead": dead,
        }
    )


def test_mold_versions_prints_and_assemblies_are_one_shape() -> None:
    for part in ("3001", "3001a", "3001b", "3001c", "3001pr0001", "3001pb01"):
        assert shapeOf(part) == "3001"
    assert shapeOf("3626cpr1234") == "3626"


def test_only_exited_pieces_since_the_profile_count() -> None:
    _record("a", "3001")
    _record("b", "3001b", color="5")
    _record("c", "3001", bin_=(0, 0, 1))  # went to a bin of its own
    _record("d", "3001", at=NOW - 100)  # before the profile was put in place
    _record("e", "3001", dead=True)  # never got anywhere
    _record("f", "3001", status="classifying")  # still on its way
    _record("g", None, status="unknown")
    counts = piece_records.exitedPartCountsSince(NOW)
    assert sorted(counts["parts"]) == [("3001", "name of 3001", 1), ("3001b", "name of 3001b", 1)]
    assert counts["unidentified"] == 1


def test_shapes_come_most_pieces_first_with_their_variants() -> None:
    shapes = groupByShape(
        [
            ("3001a", "Brick 2 x 4 old", 2),
            ("3001", "Brick 2 x 4", 1),
            ("3003", "Brick 2 x 2", 1),
            ("3022", "Plate 2 x 2", 5),
            ("3001b", None, 3),
        ]
    )
    assert [(s["part_id"], s["pieces"]) for s in shapes] == [("3001", 6), ("3022", 5), ("3003", 1)]
    assert shapes[0]["part_name"] == "Brick 2 x 4"  # the shape's own name wins over a variant's
    assert shapes[0]["variants"][0] == {"part_id": "3001b", "pieces": 3}


def test_every_variant_and_colour_of_a_shape_reaches_its_rule_in_count_order() -> None:
    shapes = groupByShape([("3003", "Brick 2 x 2", 1), ("3001", "Brick 2 x 4", 9)])
    artifact = buildArtifact(shapes, name="Resort", description="", resort={"of": "Main", "round": 1})
    assert [rule["id"] for rule in artifact["rules"]] == ["resort_3001", "resort_3003"]
    router = ProfileRouter(artifact["program"])
    for part, color in (("3001", "1"), ("3001c", "5"), ("3001pr0042", None), ("3003", "11")):
        assert router.route(part, color) == f"resort_{shapeOf(part)}"
    assert router.route("3004", "1") == MISC_CATEGORY


def test_a_resort_of_a_resort_counts_on_from_the_original() -> None:
    original, name, round_ = resortNames("Main", None)
    assert (original, round_) == ("Main", 1) and name.startswith("Resort 1 of Main")
    original, name, round_ = resortNames(name, {"of": "Main", "round": 1})
    assert (original, round_) == ("Main", 2) and name.startswith("Resort 2 of Main")


def test_the_biggest_bins_go_to_the_most_pieces_and_never_the_exit_or_a_pinned_bin(monkeypatch) -> None:
    from types import SimpleNamespace

    from server.routers import bins

    layout = SimpleNamespace(
        layers=[
            SimpleNamespace(enabled=True, section_enabled=None, sections=[[None, None]]),
            SimpleNamespace(enabled=True, section_enabled=None, sections=[[None, None, None]]),
        ]
    )
    categories = [[[[], []]], [[[], [], []]]]
    saved = {}
    monkeypatch.setattr(bins, "getBinLayout", lambda: layout)
    monkeypatch.setattr(bins, "get_exit_bin", lambda: {"layer_index": 1, "section_index": 0, "bin_index": 0})
    monkeypatch.setattr(bins, "_current_not_in_inventory", lambda: [[[False, False]], [[False, False, False]]])
    monkeypatch.setattr(bins, "_current_bin_part_patterns", lambda: [[[[], []]], [[[], ["3003"], []]]])
    monkeypatch.setattr(bins, "_current_bin_categories", lambda: categories)
    monkeypatch.setattr(bins, "_apply_and_persist_bin_categories", lambda c: saved.setdefault("c", c))

    placed = bins.assign_ranked_categories(["most", "second", "third", "fourth"])
    # Bottom layer (1) first, skipping its exit bin (0) and its pinned bin (1).
    assert [(p["category_id"], p["bin"]) for p in placed] == [
        ("most", [1, 0, 2]),
        ("second", [0, 0, 0]),
        ("third", [0, 0, 1]),
    ]
    assert saved["c"][1][0][0] == []
