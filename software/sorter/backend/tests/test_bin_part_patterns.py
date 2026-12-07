import copy
import unittest
from unittest.mock import patch

from irl.bin_layout import (
    BinLayoutConfig,
    LayerConfig,
    applyPartPatterns,
    extractPartPatterns,
    layoutMatchesPartPatterns,
    mkLayoutFromConfig,
    partPatternMatches,
)
from server.routers import bins


class PartPatternMatchesTests(unittest.TestCase):
    def test_a_bare_id_matches_only_itself(self) -> None:
        self.assertTrue(partPatternMatches("3003", "3003"))
        self.assertFalse(partPatternMatches("3003a", "3003"))
        self.assertFalse(partPatternMatches("30033", "3003"))

    def test_a_starred_id_matches_every_variant_but_not_the_bare_part(self) -> None:
        variants = ["3003a", "3003c", "3003b", "3003c01", "3003d", "3003pr0053", "3003pr0001"]
        for part_id in variants:
            self.assertTrue(partPatternMatches(part_id, "3003*"), part_id)
        self.assertFalse(partPatternMatches("3003", "3003*"))
        self.assertTrue(partPatternMatches("30030", "300*"))


class PartPatternLayoutRoundTripTests(unittest.TestCase):
    def test_extract_apply_and_match_round_trip(self) -> None:
        config = BinLayoutConfig(layers=[LayerConfig(sections=[["small", "small"]])])
        layout = mkLayoutFromConfig(config)
        self.assertTrue(layoutMatchesPartPatterns(layout, [[[[], []]]]))
        self.assertFalse(layoutMatchesPartPatterns(layout, [[[[]]]]))

        applyPartPatterns(layout, [[[["3003"], ["3003*"]]]])
        self.assertEqual(["3003"], layout.layers[0].sections[0].bins[0].part_patterns)
        self.assertEqual(["3003*"], layout.layers[0].sections[0].bins[1].part_patterns)
        self.assertEqual([[[["3003"], ["3003*"]]]], extractPartPatterns(layout))


class AssignBinPartPatternsTests(unittest.TestCase):
    def test_a_pattern_moves_out_of_its_previous_bin(self) -> None:
        patterns = [[[["3003"], []]]]

        with (
            patch("server.routers.bins._current_bin_part_patterns", return_value=copy.deepcopy(patterns)),
            patch("server.routers.bins._apply_and_persist_bin_part_patterns") as persist_mock,
        ):
            result = bins.assign_bin_part_patterns(
                layer_index=0, section_index=0, bin_index=1, part_patterns=["3003", "3003*"]
            )

        self.assertEqual(["3003", "3003*"], result["part_patterns"])
        persisted = persist_mock.call_args.args[0]
        self.assertEqual([], persisted[0][0][0])
        self.assertEqual(["3003", "3003*"], persisted[0][0][1])

    def test_a_bare_star_is_rejected(self) -> None:
        with patch("server.routers.bins._current_bin_part_patterns", return_value=[[[[]]]]):
            with self.assertRaises(Exception):
                bins.assign_bin_part_patterns(layer_index=0, section_index=0, bin_index=0, part_patterns=["*"])


if __name__ == "__main__":
    unittest.main()
