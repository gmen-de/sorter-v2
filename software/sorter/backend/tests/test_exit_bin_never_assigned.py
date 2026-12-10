"""The configured exit bin is the discard: no assignment path — manual, the
rules preassignment that comes with a sorting profile, or the dynamic
auto-assign in positioning.py (test_exit_bin_stays_free.py) — ever gives it
a category."""

from __future__ import annotations

import copy
import unittest
from unittest.mock import patch

from server.routers import bins, sorting_profiles

EXIT = {"layer_index": 0, "section_index": 0, "bin_index": 1}


class ManualAssignmentTests(unittest.TestCase):
    def test_assigning_a_category_to_the_exit_bin_is_refused(self) -> None:
        categories = [[[[], []]]]
        with (
            patch.object(bins, "_current_bin_categories", return_value=copy.deepcopy(categories)),
            patch.object(bins, "get_exit_bin", return_value=EXIT),
            patch.object(bins, "_apply_and_persist_bin_categories") as persist_mock,
        ):
            with self.assertRaises(Exception):
                bins.assign_bin_categories(
                    layer_index=0, section_index=0, bin_index=1, category_ids=["cat_a"]
                )
            persist_mock.assert_not_called()

    def test_clearing_the_exit_bin_is_still_allowed(self) -> None:
        categories = [[[[], []]]]
        with (
            patch.object(bins, "_current_bin_categories", return_value=copy.deepcopy(categories)),
            patch.object(bins, "get_exit_bin", return_value=EXIT),
            patch.object(bins, "_apply_and_persist_bin_categories") as persist_mock,
        ):
            result = bins.assign_bin_categories(
                layer_index=0, section_index=0, bin_index=1, category_ids=[]
            )
        self.assertEqual([], result["category_ids"])
        persist_mock.assert_called_once()

    def test_a_normal_bin_is_unaffected(self) -> None:
        categories = [[[[], []]]]
        with (
            patch.object(bins, "_current_bin_categories", return_value=copy.deepcopy(categories)),
            patch.object(bins, "get_exit_bin", return_value=EXIT),
            patch.object(bins, "_apply_and_persist_bin_categories") as persist_mock,
        ):
            result = bins.assign_bin_categories(
                layer_index=0, section_index=0, bin_index=0, category_ids=["cat_a"]
            )
        self.assertEqual(["cat_a"], result["category_ids"])
        persist_mock.assert_called_once()


class RulesPreassignmentTests(unittest.TestCase):
    def test_the_exit_bin_is_skipped_when_seeding_rules(self) -> None:
        # Three bins, the middle one the exit bin, two rules to seed: rule 0
        # goes to bin 0, rule 1 is skipped past the exit bin into bin 2.
        categories = [[[[], [], []]]]
        artifact = {"rules": [{"id": "rule_a"}, {"id": "rule_b"}]}
        with (
            patch.object(sorting_profiles, "_current_bin_categories", return_value=copy.deepcopy(categories)),
            patch.object(sorting_profiles, "get_exit_bin", return_value=EXIT),
            patch.object(sorting_profiles, "_apply_and_persist_bin_categories") as persist_mock,
        ):
            assigned = sorting_profiles._preassign_bins_from_rules(artifact)

        self.assertEqual(2, assigned)
        persisted = persist_mock.call_args.args[0]
        self.assertEqual(["rule_a"], persisted[0][0][0])
        self.assertEqual([], persisted[0][0][1])  # the exit bin: untouched
        self.assertEqual(["rule_b"], persisted[0][0][2])

    def test_without_an_exit_bin_every_bin_is_eligible(self) -> None:
        categories = [[[[], []]]]
        artifact = {"rules": [{"id": "rule_a"}, {"id": "rule_b"}]}
        with (
            patch.object(sorting_profiles, "_current_bin_categories", return_value=copy.deepcopy(categories)),
            patch.object(sorting_profiles, "get_exit_bin", return_value=None),
            patch.object(sorting_profiles, "_apply_and_persist_bin_categories") as persist_mock,
        ):
            assigned = sorting_profiles._preassign_bins_from_rules(artifact)

        self.assertEqual(2, assigned)
        persisted = persist_mock.call_args.args[0]
        self.assertEqual(["rule_a"], persisted[0][0][0])
        self.assertEqual(["rule_b"], persisted[0][0][1])


if __name__ == "__main__":
    unittest.main()
