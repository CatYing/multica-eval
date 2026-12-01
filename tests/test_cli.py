import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from multica_eval.cli import main
from multica_eval.rules import RULES


class CliTests(unittest.TestCase):
    def test_exports_completed_scan_and_blank_review_labels(self):
        def fake_scan(directory, **args):
            self.assertEqual(args["sections"], ["explicit"])
            (directory / "explicit.jsonl").write_text(
                '{"workspace_id":"w1","input_task_id":"a","requested_skill_id":"x"}\n'
            )
            return {"workspace_id": None, "start_at": None, "end_at": None,
                    "rules": [{"key":"explicit","title":"Q08","rows":1,"status":"ok","interpretation":"样例"}]}

        with tempfile.TemporaryDirectory() as parent, patch("multica_eval.cli.run_database", fake_scan):
            target = Path(parent) / "out"
            args = ["scan", "--rules", "explicit", "--out", str(target)]
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(args), 0)
                self.assertEqual(main(args), 2)
            self.assertIn("a,x,,explicit,", (target / "skill_review.csv").read_text())
            self.assertIn(",w1\n", (target / "skill_review.csv").read_text())
            self.assertIn("全部可见工作区", (target / "report.md").read_text())
            self.assertEqual(json.loads((target / "summary.json").read_text())["rules"][0]["rows"], 1)

    def test_default_scan_runs_every_bulk_rule_without_filters(self):
        with tempfile.TemporaryDirectory() as parent, patch("multica_eval.cli.run_database") as scan:
            scan.return_value = {"workspace_id": None, "start_at": None, "end_at": None,
                                 "rules": [{"key": "inventory", "title": "Q00", "rows": 1,
                                            "status": "ok", "interpretation": "盘点"}]}
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["scan", "--out", str(Path(parent) / "out")]), 0)
            params = scan.call_args.kwargs
            self.assertEqual(params["sections"], [key for key, rule in RULES.items() if rule.scope != "task"])
            for name in ("workspace_id", "start_at", "end_at", "task_id"):
                self.assertIsNone(params[name])

    def test_bad_connection_leaves_no_partial_export(self):
        with tempfile.TemporaryDirectory() as parent, patch("multica_eval.cli.run_database", side_effect=RuntimeError("offline")):
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["scan", "--out", str(Path(parent) / "out")]), 2)
            self.assertEqual(list(Path(parent).iterdir()), [])
