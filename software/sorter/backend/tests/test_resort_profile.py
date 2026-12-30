"""A resort profile takes the pieces that went to the exit since the running
profile was put in place, one rule per shape (colour and mold version do not
matter), the shapes with the most pieces first."""

from __future__ import annotations

import pytest

import piece_records
from resort_profile import (
    LARGE_BOX_MM3,
    boxMaxDimensionMm,
    boxVolumeMm3,
    buildHiveDocument,
    binLabel,
    estimateBoxMm3,
    estimateMaxDimensionMm,
    MIN_PIECES,
    groupByShape,
    groupPlacements,
    isLarge,
    nextRunName,
    planPlacement,
    shapeOf,
    smallBinLimitMm,
)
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


def test_until_excludes_what_exited_after_a_later_profile_took_over() -> None:
    _record("a", "3001", at=NOW + 10)  # the clean window
    _record("b", "3001", at=NOW + 1000)  # after the jam, under the next profile
    counts = piece_records.exitedPartCountsSince(NOW, until=NOW + 500)
    assert counts["parts"] == [("3001", "name of 3001", 1)]
    assert piece_records.exitedPartCountsSince(NOW)["parts"] == [("3001", "name of 3001", 2)]


def test_the_exit_bin_counts_as_the_exit() -> None:
    _record("a", "3001", bin_=(0, 3, 0))  # recorded in the exit bin itself
    _record("b", "3001a", bin_=(0, 3, 0))
    _record("c", "3003", bin_=(0, 0, 1))  # a bin of its own
    _record("d", "3022")  # no bin at all
    counts = piece_records.exitedPartCountsSince(NOW, (0, 3, 0))
    assert sorted(counts["parts"]) == [("3001", "name of 3001", 1), ("3001a", "name of 3001a", 1), ("3022", "name of 3022", 1)]
    assert piece_records.exitedPartCountsSince(NOW)["parts"] == [("3022", "name of 3022", 1)]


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


def test_the_document_names_each_shape_and_its_variants_in_order() -> None:
    placed = groupByShape([("3003", "Brick 2 x 2", 1), ("3001", "Brick 2 x 4", 9), ("3001a", None, 2)])
    document = buildHiveDocument(placed, name="Run #3", description="x")
    assert [r["id"] for r in document["rules"]] == ["resort_3001", "resort_3003"]
    assert document["rules"][0]["conditions"] == [
        {"field": "bricklink_id", "op": "in", "value": ["3001", "3001a"]}
    ]


def test_sizes_come_from_the_box_else_the_name() -> None:
    box = {"dimensions": {"bbox_x_mm": 16, "bbox_y_mm": 16, "bbox_z_mm": 11.2}}
    assert boxVolumeMm3(box) > LARGE_BOX_MM3 and isLarge(boxVolumeMm3(box))
    assert boxVolumeMm3({"dimensions": {"bbox_x_mm": 16}}) is None
    assert isLarge(estimateBoxMm3("Brick 2 x 2"))
    assert not isLarge(estimateBoxMm3("Plate 1 x 4"))
    assert not isLarge(estimateBoxMm3("Tile 2 x 2"))
    assert not isLarge(None)  # unknown counts as small


def test_a_long_thin_shape_is_large_even_with_a_small_volume() -> None:
    # Tile 1 x 8: ~64mm long, ~1.6k mm3 — well under LARGE_BOX_MM3, but too
    # long for an 18-bin layer's 50mm (a clog waiting to happen).
    volume = estimateBoxMm3("Tile 1 x 8")
    max_dim = estimateMaxDimensionMm("Tile 1 x 8")
    assert volume < LARGE_BOX_MM3
    assert max_dim == 64.0
    assert not isLarge(volume)  # volume alone still says small
    assert isLarge(volume, max_dim, 50.0)  # too long for the small bin's layer
    assert not isLarge(volume, max_dim, 80.0)  # fits a looser layer's limit
    assert not isLarge(volume, None, 50.0)  # no length known: falls back to volume
    assert not isLarge(volume, max_dim, None)  # no limit to check against


def test_box_max_dimension_takes_the_longest_axis() -> None:
    box = {"dimensions": {"bbox_x_mm": 64, "bbox_y_mm": 8, "bbox_z_mm": 3.2}}
    assert boxMaxDimensionMm(box) == 64.0
    assert boxMaxDimensionMm({"dimensions": {"bbox_x_mm": 16}}) == 16.0
    assert boxMaxDimensionMm({"dimensions": {}}) is None
    assert boxMaxDimensionMm(None) is None


def test_small_bin_limit_is_the_tightest_among_the_small_bins() -> None:
    slots = [
        {"address": (0, 0, 0), "per_section": 2, "max_dimension_mm": 80.0},  # large bin
        {"address": (1, 0, 0), "per_section": 3, "max_dimension_mm": 50.0},  # small bin
        {"address": (2, 0, 0), "per_section": 3, "max_dimension_mm": 40.0},  # tighter small bin
    ]
    assert smallBinLimitMm(slots) == 40.0
    assert smallBinLimitMm([]) is None
    # Only large bins, or small bins with no cap configured: nothing to check.
    assert smallBinLimitMm([{"address": (0, 0, 0), "per_section": 2, "max_dimension_mm": 80.0}]) is None
    assert smallBinLimitMm([{"address": (0, 0, 0), "per_section": 2, "max_dimension_mm": None}]) is None


def _slots(layout: list[int]) -> list[dict]:
    # layout: bins per section of each layer, one section per layer.
    return [
        {"address": (layer, 0, bin_), "per_section": per}
        for layer, per in enumerate(layout)
        for bin_ in range(per)
    ]


def _shape(part: str, pieces: int, large: bool) -> dict:
    return {"part_id": part, "part_name": part, "pieces": pieces, "variants": [], "large": large}


def test_large_shapes_take_the_large_bins_and_small_ones_the_small_bins() -> None:
    slots = _slots([2, 3])  # 2 large bins (half sections), 3 small
    shapes = [_shape("L1", 90, True), _shape("S1", 80, False), _shape("L2", 70, True), _shape("S2", 60, False)]
    placed, unplaced = planPlacement(shapes, slots)
    where = {s["part_id"]: s["address"] for s in placed}
    assert where["L1"][0] == where["L2"][0] == 0 and where["S1"][0] == where["S2"][0] == 1
    assert unplaced == []


def test_small_shapes_fill_the_large_bins_that_are_left() -> None:
    slots = _slots([2, 3])  # 2 large bins, 3 small
    shapes = [_shape("L1", 90, True)] + [_shape(f"S{i}", 50 - i, False) for i in range(5)]
    placed, unplaced = planPlacement(shapes, slots)
    assert len(placed) == 5 and [s["part_id"] for s in unplaced] == ["S4"]
    classes = {s["part_id"]: s["bin_class"] for s in placed}
    assert classes["L1"] == "large" and sum(1 for c in classes.values() if c == "large") == 2


def test_a_large_shape_never_goes_to_a_small_bin() -> None:
    slots = _slots([1, 3])
    shapes = [_shape("L1", 90, True), _shape("L2", 80, True), _shape("S1", 5, False)]
    placed, unplaced = planPlacement(shapes, slots)
    assert [s["part_id"] for s in unplaced] == ["L2"]
    assert {s["part_id"] for s in placed} == {"L1", "S1"}


def test_the_shape_with_the_most_volume_gets_a_bin_first_and_rare_ones_none() -> None:
    slots = _slots([2])  # two large bins
    shapes = [
        {**_shape("many", 40, True), "volume": 40_000},
        {**_shape("heavy", 5, True), "volume": 90_000},
        {**_shape("few", 2, True), "volume": 500_000},  # too few pieces
        {**_shape("light", 30, True), "volume": 10_000},
    ]
    placed, unplaced = planPlacement(shapes, slots, MIN_PIECES)
    assert [s["part_id"] for s in placed] == ["heavy", "many"]
    assert [s["part_id"] for s in unplaced] == ["light"]


def test_shapes_given_one_bin_are_one_rule_with_all_their_parts() -> None:
    placed = [
        {**_shape("3001", 9, True), "address": (0, 0, 1), "variants": [{"part_id": "3001a", "pieces": 2}]},
        {**_shape("3003", 5, True), "address": (0, 0, 2)},
        {**_shape("3004", 4, True), "address": (0, 0, 1)},
    ]
    assert [(g["category"], g["address"], [s["part_id"] for s in g["shapes"]]) for g in groupPlacements(placed)] == [
        ("resort_3001", (0, 0, 1), ["3001", "3004"]),
        ("resort_3003", (0, 0, 2), ["3003"]),
    ]
    rules = buildHiveDocument(placed, name="x", description="y")["rules"]
    assert [r["id"] for r in rules] == ["resort_3001", "resort_3003"]
    assert rules[0]["conditions"][0]["value"] == ["3001", "3001a", "3004"]
    assert rules[0]["name"].endswith("and 1 more")


def test_the_next_run_counts_on_and_skips_taken_names() -> None:
    assert nextRunName("StudSphere Run #2", set()) == "StudSphere Run #3"
    assert nextRunName("StudSphere Run #2", {"studsphere run #3"}) == "StudSphere Run #4"
    assert nextRunName("first run", set()) == "first run #2"
    assert binLabel((0, 3, 0)) == "l1-s4-b1"


def test_the_bins_to_give_out_are_in_reading_order_without_the_exit(monkeypatch) -> None:
    from types import SimpleNamespace

    from server.routers import bins

    layout = SimpleNamespace(
        layers=[
            SimpleNamespace(enabled=True, section_enabled=None, sections=[[None, None]]),
            SimpleNamespace(enabled=True, section_enabled=None, sections=[[None, None, None]]),
        ]
    )
    monkeypatch.setattr(bins, "getBinLayout", lambda: layout)
    monkeypatch.setattr(bins, "get_exit_bin", lambda: {"layer_index": 0, "section_index": 0, "bin_index": 0})
    monkeypatch.setattr(bins, "_current_not_in_inventory", lambda: [[[False, False]], [[False, False, False]]])
    slots = bins.bin_slots()
    assert [(s["address"], s["per_section"]) for s in slots] == [
        ((0, 0, 1), 2), ((1, 0, 0), 3), ((1, 0, 1), 3), ((1, 0, 2), 3),
    ]


def test_the_exit_bin_shapes_come_from_the_bins_whole_content(monkeypatch) -> None:
    """The Exit Bin page lists what the bin holds now, colours added up and
    molds folded into one shape; items with no part number are counted apart."""
    import piece_records
    from server.routers import bins, sorting_profiles

    items = [
        {"part_id": "3001", "color_id": "5", "count": 10, "brickognize_preview_url": "https://x/3001/5.webp"},
        {"part_id": "3001", "color_id": "1", "count": 30, "brickognize_preview_url": "https://x/3001/1.webp"},
        {"part_id": "3001pb007", "color_id": "1", "count": 2, "brickognize_preview_url": "https://x/pb.webp"},
        {"part_id": "3022", "color_id": "1", "count": 4, "brickognize_preview_url": None},
        {"part_id": None, "color_id": None, "count": 7},
    ]
    monkeypatch.setattr(sorting_profiles, "get_exit_bin", lambda: {"layer_index": 0, "section_index": 3, "bin_index": 0})
    monkeypatch.setattr(
        bins,
        "get_bin_contents",
        lambda: {"bins": [{"layer_index": 0, "section_index": 3, "bin_index": 0, "items": items}, {"layer_index": 1, "section_index": 0, "bin_index": 0, "items": [{"part_id": "9999", "count": 99}]}]},
    )
    monkeypatch.setattr(piece_records, "partNames", lambda ids: {"3001": "Brick 2 x 4", "3022": "Plate 2 x 2"})
    shapes, pieces, unidentified = sorting_profiles._exit_bin_shapes()
    assert [s["part_id"] for s in shapes] == ["3001", "3022"]
    assert shapes[0]["pieces"] == 42 and shapes[0]["part_name"] == "Brick 2 x 4"
    assert shapes[0]["preview_url"] == "https://x/3001/1.webp"
    assert shapes[1]["preview_url"] is None
    assert (pieces, unidentified) == (46, 7)


def test_an_unknown_source_is_refused() -> None:
    import pytest
    from fastapi import HTTPException
    from server.routers import sorting_profiles

    with pytest.raises(HTTPException):
        sorting_profiles._resort_source("nonsense", None, None)
