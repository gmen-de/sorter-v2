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
