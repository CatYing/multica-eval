import csv
import tempfile
import unittest
from pathlib import Path

from multica_eval.outcomes import SKILL_COLUMNS, TRIAL_COLUMNS, aggregate_skills, compare_trials


class OutcomeTests(unittest.TestCase):
    def make_csv(self, columns, rows):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "labels.csv"
        with path.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(columns)
            writer.writerows(rows)
        return path

    def test_skills_merge_opportunities_but_keep_unknowns(self):
        results = aggregate_skills(self.make_csv(SKILL_COLUMNS, [
            ["o1", "build", "", "natural", 1, 1, 1, 0, ""],
            ["o1", "build", "1", "natural", 1, 1, 1, 0, 1],
            ["o2", "build", "1", "natural", 1, 1, 1, "unknown", ""],
            ["o3", "build", "1", "natural", 1, 1, 0, "", ""],
            ["o4", "build", "1", "natural", 0, 1, 1, "", ""],
            ["o5", "build", "", "explicit", 1, "", "", "", ""],
        ]))
        self.assertEqual((results["input_rows"], results["opportunities"]), (6, 5))
        explicit, natural = results["groups"]
        self.assertIsNone(explicit["version"])
        self.assertIsNone(explicit["selection"]["rate_among_known"])
        self.assertEqual(natural["first_pass"]["eligible"], 2)
        self.assertEqual(natural["first_pass"]["coverage"], 0.5)
        self.assertEqual(natural["first_pass"]["rate_among_known"], 0)
        self.assertEqual(natural["final_pass"]["rate_among_known"], 1)
        self.assertEqual(natural["selection"]["rate_among_known"], 2/3)
        self.assertEqual(natural["false_selection"]["yes"], 1)

    def test_skill_labels_reject_conflicts(self):
        row = ["o1", "build", "1", "natural", 1, 1, 1, 0, 0]
        with self.assertRaisesRegex(ValueError, "conflicting final_pass"):
            aggregate_skills(self.make_csv(SKILL_COLUMNS, [row, row[:-1] + [1]]))
        with self.assertRaisesRegex(ValueError, "confirmed selection"):
            aggregate_skills(self.make_csv(SKILL_COLUMNS, [row[:6] + [0, 0, 0]]))

    def test_compare_pairs_are_case_weighted_and_keep_failures(self):
        trials = [
            ["a", "baseline", 1, 0, 40], ["a", "candidate", 1, 1, 60],
            ["a", "candidate", 2, 1, 80], ["a", "candidate", 2, 1, 80],
            ["b", "baseline", 1, 1, 10], ["b", "candidate", 1, 1, 10],
            ["c", "baseline", 1, 0, 100], ["c", "candidate", 1, "", ""],
            ["d", "baseline", 1, "", ""],
        ]
        result = compare_trials(self.make_csv(TRIAL_COLUMNS, trials))
        self.assertEqual((result["distinct_trials"], result["independent_cases"]), (8, 4))
        self.assertEqual(result["matched_cases"], 3)
        self.assertEqual(result["unmatched"]["baseline_only"], ["d"])
        self.assertEqual(result["fully_judged_pairs"], 2)
        self.assertEqual(result["mean_case_acceptance_delta"], 0.5)
        self.assertEqual(result["mean_case_acceptance_delta_bounds"], [1/3, 2/3])
        self.assertEqual(result["mean_case_elapsed_delta_seconds"], 15)
        self.assertEqual(result["fully_timed_pairs"], 2)

    def test_invalid_input_or_conflicting_trial(self):
        row = ["a", "baseline", "r1", "false", "10"]
        with self.assertRaisesRegex(ValueError, "conflicting elapsed_seconds"):
            compare_trials(self.make_csv(TRIAL_COLUMNS, [row, row[:-1] + ["11"]]))
        for duration in ["-1", "Infinity", "NaN", "no"]:
            with self.subTest(duration=duration), self.assertRaisesRegex(ValueError, "elapsed_seconds"):
                compare_trials(self.make_csv(TRIAL_COLUMNS, [row[:-1] + [duration]]))
        with self.assertRaisesRegex(ValueError, "row length"):
            compare_trials(self.make_csv(TRIAL_COLUMNS, [["x"]]))
        result = compare_trials(self.make_csv(TRIAL_COLUMNS, []))
        self.assertEqual(result["matched_cases"], 0)
        self.assertIsNone(result["mean_case_acceptance_delta"])


if __name__ == "__main__":
    unittest.main()
