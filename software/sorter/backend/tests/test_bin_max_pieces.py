import copy
import unittest
from unittest.mock import patch

from irl.bin_layout import (
    BinLayoutConfig,
    LayerConfig,
    applyBinMaxPieces,
    extractBinMaxPieces,
    layoutMatchesBinMaxPieces,
    mkLayoutFromConfig,
)
from server.routers import bins


class BinMaxPiecesLayoutRoundTripTests(unittest.TestCase):
    def test_extract_apply_and_match_round_trip(self) -> None:
        config = BinLayoutConfig(layers=[LayerConfig(sections=[["small", "small"]])])
        layout = mkLayoutFromConfig(config)
        self.assertTrue(layoutMatchesBinMaxPieces(layout, [[[None, None]]]))
        self.assertFalse(layoutMatchesBinMaxPieces(layout, [[[None]]]))

        applyBinMaxPieces(layout, [[[5, None]]])
        self.assertEqual(5, layout.layers[0].sections[0].bins[0].max_pieces)
        self.assertIsNone(layout.layers[0].sections[0].bins[1].max_pieces)
        self.assertEqual([[[5, None]]], extractBinMaxPieces(layout))


class AssignBinMaxPiecesTests(unittest.TestCase):
    def test_sets_an_override(self) -> None:
        values = [[[None, None]]]

        with (
            patch("server.routers.bins._current_bin_max_pieces", return_value=copy.deepcopy(values)),
            patch("server.routers.bins._apply_and_persist_bin_max_pieces") as persist_mock,
        ):
            result = bins.assign_bin_max_pieces(layer_index=0, section_index=0, bin_index=1, max_pieces=12)

        self.assertEqual(12, result["max_pieces"])
        persisted = persist_mock.call_args.args[0]
        self.assertIsNone(persisted[0][0][0])
        self.assertEqual(12, persisted[0][0][1])

    def test_none_clears_the_override(self) -> None:
        values = [[[7, None]]]

        with (
            patch("server.routers.bins._current_bin_max_pieces", return_value=copy.deepcopy(values)),
            patch("server.routers.bins._apply_and_persist_bin_max_pieces") as persist_mock,
        ):
            result = bins.assign_bin_max_pieces(layer_index=0, section_index=0, bin_index=0, max_pieces=None)

        self.assertIsNone(result["max_pieces"])
        persisted = persist_mock.call_args.args[0]
        self.assertIsNone(persisted[0][0][0])

    def test_a_negative_value_is_rejected(self) -> None:
        with patch("server.routers.bins._current_bin_max_pieces", return_value=[[[None]]]):
            with self.assertRaises(Exception):
                bins.assign_bin_max_pieces(layer_index=0, section_index=0, bin_index=0, max_pieces=-1)

    def test_an_invalid_bin_index_is_rejected(self) -> None:
        with patch("server.routers.bins._current_bin_max_pieces", return_value=[[[None]]]):
            with self.assertRaises(Exception):
                bins.assign_bin_max_pieces(layer_index=0, section_index=0, bin_index=5, max_pieces=3)


class PositioningBinMaxPiecesPrecedenceTests(unittest.TestCase):
    """Mirrors tests/test_exit_bin_stays_free.py's fixture shape."""

    def _positioning(self, bins):
        from types import SimpleNamespace

        section = SimpleNamespace(enabled=True, bins=bins)
        layer = SimpleNamespace(enabled=True, sections=[section], max_pieces_per_bin=3)
        from subsystems.distribution.positioning import Positioning

        p = Positioning.__new__(Positioning)
        p.layout = SimpleNamespace(layers=[layer])
        p.chute = SimpleNamespace(isBinReachable=lambda address: True)
        p.logger = SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)
        p._isLayerUsable = lambda index: True
        return p

    def _assign(self, p, category, counts):
        from subsystems.distribution import positioning as pos

        with (
            patch.object(pos, "_configuredExitBin", return_value=None),
            patch.object(pos, "_persistBinCategories", lambda layout: None),
            patch("bin_contents.get_current_bin_piece_counts", return_value=counts),
        ):
            return p._findOrAssignBinForCategory(category)[0]

    def test_a_bin_override_is_enforced_even_below_the_layer_default(self) -> None:
        from types import SimpleNamespace

        full = SimpleNamespace(category_ids=["cat"], not_in_inventory=False, max_pieces=2)
        other = SimpleNamespace(category_ids=["cat"], not_in_inventory=False, max_pieces=None)
        p = self._positioning([full, other])
        # Layer default is 3, bin 0 overrides to 2 and already has 2: skipped
        # even though the layer default would still allow it.
        address = self._assign(p, "cat", {(0, 0, 0): 2, (0, 0, 1): 2})
        self.assertEqual(1, address.bin_index)

    def test_the_layer_default_still_applies_without_a_bin_override(self) -> None:
        from types import SimpleNamespace

        b = SimpleNamespace(category_ids=["cat"], not_in_inventory=False, max_pieces=None)
        p = self._positioning([b])
        # Layer default is 3; at 3 pieces the bin with no override is full.
        self.assertIsNone(self._assign(p, "cat", {(0, 0, 0): 3}))


if __name__ == "__main__":
    unittest.main()
