"""An auto profile sorts by shape: each shape takes the next free bin that fits
it and keeps it, and what has no bin is left for the exit."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from sorting_profile import ProfileRouter
from subsystems.distribution import positioning as pos
from subsystems.distribution.positioning import Positioning

AUTO = {"rules": [], "fallback": {"by": "shape"}, "default": "misc"}


def test_every_variant_and_colour_of_a_shape_is_one_category() -> None:
    router = ProfileRouter(AUTO)
    assert router.sortsByShape
    names = {router.route(pid, color) for pid, color in [("3022", "5"), ("3022", "1"), ("3022a", "5"), ("3022pr0001", "4")]}
    assert names == {"3022"}
    assert router.route("3001", "5") != router.route("3022", "5")


def test_a_profile_without_the_fallback_is_not_by_shape() -> None:
    assert not ProfileRouter({"rules": [], "default": "misc"}).sortsByShape


def _positioning(layers: list[tuple[int, float | None]]) -> Positioning:
    """layers: (bins in the layer, its max dimension in mm)."""
    built = []
    for count, limit in layers:
        section = SimpleNamespace(
            enabled=True, bins=[SimpleNamespace(category_ids=[], not_in_inventory=False) for _ in range(count)]
        )
        built.append(SimpleNamespace(enabled=True, sections=[section], max_pieces_per_bin=None, max_dimension_mm=limit))
    p = Positioning.__new__(Positioning)
    p.layout = SimpleNamespace(layers=built)
    p.chute = SimpleNamespace(isBinReachable=lambda address: True)
    p.logger = SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)
    p._isLayerUsable = lambda index: True
    return p


def _assign(p: Positioning, category: str, size=None, by_shape=True):
    with (
        patch.object(pos, "_configuredExitBin", return_value=None),
        patch.object(pos, "_persistBinCategories", lambda layout: None),
        patch.object(pos, "_allowMultiCategoryBins", return_value=True),
        patch("bin_contents.get_current_bin_piece_counts", return_value={}),
    ):
        return p._findOrAssignBinForCategory(category, piece_max_mm=size, one_category_per_bin=by_shape)[0]


def _key(address):
    return None if address is None else (address.layer_index, address.bin_index)


def test_the_same_shape_goes_back_to_its_bin_and_a_new_one_takes_the_next() -> None:
    p = _positioning([(3, None)])
    first = _assign(p, "3022")
    assert _key(first) == (0, 0)
    assert _key(_assign(p, "3001")) == (0, 1)
    assert _key(_assign(p, "3022")) == (0, 0)


def test_when_every_bin_is_taken_a_new_shape_gets_none_even_with_combining_on() -> None:
    p = _positioning([(2, None)])
    _assign(p, "a")
    _assign(p, "b")
    assert _assign(p, "c") is None
    assert _key(_assign(p, "a")) == (0, 0)


def test_a_wide_piece_never_takes_a_bin_it_does_not_fit() -> None:
    p = _positioning([(2, 40.0), (2, 80.0)])
    assert _key(_assign(p, "big", size=60.0)) == (1, 0)
    assert _key(_assign(p, "big2", size=60.0)) == (1, 1)
    assert _assign(p, "big3", size=60.0) is None


def test_a_small_piece_takes_the_tightest_layer_and_keeps_wide_ones_free() -> None:
    p = _positioning([(2, 80.0), (2, 40.0)])
    assert _key(_assign(p, "small", size=20.0)) == (1, 0)
    assert _key(_assign(p, "small2", size=20.0)) == (1, 1)
    assert _key(_assign(p, "small3", size=20.0)) == (0, 0)


def _sections(sizes: list[int]) -> Positioning:
    """One layer, one section per entry holding that many bins: the fewest
    bins are the large ones."""
    sections = [
        SimpleNamespace(enabled=True, bins=[SimpleNamespace(category_ids=[], not_in_inventory=False) for _ in range(n)])
        for n in sizes
    ]
    layer = SimpleNamespace(enabled=True, sections=sections, max_pieces_per_bin=None, max_dimension_mm=None)
    p = Positioning.__new__(Positioning)
    p.layout = SimpleNamespace(layers=[layer])
    p.chute = SimpleNamespace(isBinReachable=lambda address: True)
    p.logger = SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)
    p._isLayerUsable = lambda index: True
    return p


def _by_class(p: Positioning, category: str, size_class: str):
    with (
        patch.object(pos, "_configuredExitBin", return_value=None),
        patch.object(pos, "_persistBinCategories", lambda layout: None),
        patch("bin_contents.get_current_bin_piece_counts", return_value={}),
    ):
        address = p._findOrAssignBinForCategory(category, one_category_per_bin=True, size_class=size_class)[0]
    return None if address is None else (address.section_index, address.bin_index)


def test_a_large_shape_only_takes_a_large_bin() -> None:
    p = _sections([4, 2])
    assert _by_class(p, "brick", "large") == (1, 0)
    assert _by_class(p, "brick2", "large") == (1, 1)
    assert _by_class(p, "brick3", "large") is None


def test_a_small_shape_takes_small_bins_first_and_large_ones_only_when_they_run_out() -> None:
    p = _sections([2, 1])
    assert _by_class(p, "a", "small") == (0, 0)
    assert _by_class(p, "b", "small") == (0, 1)
    assert _by_class(p, "c", "small") == (1, 0)
    assert _by_class(p, "d", "small") is None


def _piece(dims=None, name=None):
    return SimpleNamespace(piece_metadata={"dimensions": dims} if dims is not None else None, part_name=name)


def test_the_size_class_follows_the_material_not_the_box() -> None:
    # 3821 Door 1 x 3 x 1: a big box around 100 mm3 of plastic.
    door = _piece({"bbox_x_mm": 24, "bbox_y_mm": 11.2, "bbox_z_mm": 10, "volume_mm3": 100.2})
    clip_plate = _piece({"bbox_x_mm": 16, "bbox_y_mm": 13.6, "bbox_z_mm": 9.6, "volume_mm3": 95.9})
    brick = _piece({"bbox_x_mm": 8, "bbox_y_mm": 8, "bbox_z_mm": 28.8, "volume_mm3": 1250})
    assert Positioning._pieceSizeClass(door) == "small"
    assert Positioning._pieceSizeClass(clip_plate) == "small"
    assert Positioning._pieceSizeClass(brick) == "large"


def test_without_a_volume_the_box_then_the_name_decide_with_a_higher_bar() -> None:
    assert Positioning._pieceSizeClass(_piece({"bbox_x_mm": 24, "bbox_y_mm": 11.2, "bbox_z_mm": 10})) == "small"
    assert Positioning._pieceSizeClass(_piece({"bbox_x_mm": 32, "bbox_y_mm": 16, "bbox_z_mm": 11.2})) == "large"
    assert Positioning._pieceSizeClass(_piece(name="Plate 1 x 4")) == "small"
    assert Positioning._pieceSizeClass(_piece(name="Brick 2 x 4")) == "large"
    assert Positioning._pieceSizeClass(_piece(name="Something odd")) == "small"
    assert Positioning._pieceSizeClass(_piece()) == "small"


def test_every_print_and_mold_suffix_is_taken_off() -> None:
    from sorting_profile import shapeCategory

    assert {shapeCategory(p) for p in ("3626", "3626b", "3626bpr0001", "3626px13", "3626bpx5")} == {"3626"}
    assert {shapeCategory(p) for p in ("3794", "3794a", "3794b")} == {"3794"}
    assert {shapeCategory(p) for p in ("973p40c03", "973pb3627c01")} == {"973"}
    assert shapeCategory("3001") != shapeCategory("3002")


def test_numbered_variants_and_old_molds_fold_into_the_part() -> None:
    from sorting_profile import shapeCategory

    # 970 is one shape however its legs are numbered or printed.
    assert {shapeCategory(p) for p in ("970c110", "970d01", "970d31", "970d31pb01", "970cm00", "970c01")} == {"970"}
    assert {shapeCategory(p) for p in ("973", "973c001", "973pa7", "973psm", "973pse")} == {"973"}
    assert {shapeCategory(p) for p in ("3005", "3005pe1", "3002old", "3002")} == {"3005", "3002"}
    assert shapeCategory("3001old") == "3001" and shapeCategory("3001ptSs") == "3001"
    # Other families are not touched.
    assert shapeCategory("x187") == "x187" and shapeCategory("bb1389") == "bb1389"
