"""Run with MULTICA_TEST_DSN set to a disposable PostgreSQL DB with TEMP privileges."""

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from multica_eval import database
from multica_eval.rules import RULES


def fixture_id(name):
    """Match the md5(name)::uuid identifiers in the fixture."""
    return str(UUID(hex=hashlib.md5(name.encode("utf-8")).hexdigest()))


FIRST = fixture_id("workspace")
SECOND = fixture_id("other-workspace")
TASK = fixture_id("run1")
WINDOW_START = "2026-11-01T00:00:00Z"
WINDOW_END = "2026-12-01T00:00:00Z"


@unittest.skipUnless(os.environ.get("MULTICA_TEST_DSN"), "MULTICA_TEST_DSN is not configured")
class PostgresIntegrationTest(unittest.TestCase):
    def _open_fixture_session(self, _dsn):
        import psycopg
        from psycopg.rows import dict_row

        # Each production scan owns and closes its connection. Create the same
        # TEMP-only dataset for every scan; the named cursors never outlive it.
        conn = psycopg.connect(os.environ["MULTICA_TEST_DSN"],
                               options="-c search_path=pg_temp,pg_catalog -c timezone=UTC",
                               row_factory=dict_row)
        self.addCleanup(conn.close)
        with conn.transaction():
            fixture = Path(__file__).parent / "fixtures" / "postgres.sql"
            conn.execute(fixture.read_text(encoding="utf-8"), prepare=False)
            names = sorted({name for rule in RULES.values() for name in rule.required_tables})
            non_temp = conn.execute(
                "SELECT name FROM unnest(%s::text[]) AS expected(name) "
                "LEFT JOIN pg_class c ON c.oid = to_regclass(name) "
                "WHERE c.relnamespace IS DISTINCT FROM pg_my_temp_schema()",
                (names,),
            ).fetchall()
            self.assertEqual(non_temp, [])
        return conn, psycopg.Error

    def _scan(self, sections=None, **scope):
        keys = list(RULES) if sections is None else sections
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir)
            with patch.object(database, "_open_database", side_effect=self._open_fixture_session):
                result = database.run_database(output, sections=keys, **scope)
            self.assertEqual(len(result["rules"]), len(keys))
            rows = {}
            for rule in result["rules"]:
                key = rule["key"]
                self.assertEqual(rule["status"], "ok", rule)
                rows[key] = [json.loads(line) for line in
                             (output / (key + ".jsonl")).read_text(encoding="utf-8").splitlines()]
            return rows

    def test_all_rules_on_one_workspace_in_time_window(self):
        rows = self._scan(workspace_id=FIRST, task_id=TASK, start_at=WINDOW_START, end_at=WINDOW_END)
        coverage = {row["source"]: row for row in rows["coverage"]}
        self.assertEqual(sum(row["attempts"] for row in coverage.values()), 8)
        self.assertEqual(coverage["squad_marked"]["attempts"], 4)
        self.assertEqual(coverage["squad_marked"]["with_messages"], 2)
        self.assertEqual(coverage["squad_marked"]["with_reported_usage"], 1)

        # The otherwise-identical run that succeeds on its third try is excluded.
        self.assertEqual([(r["task_id"], r["review_call_seq"]) for r in rows["tools"]], [(TASK, 5)])
        self.assertEqual([r["evidence"] for r in rows["retry"]], ["v040_auto_retry_pattern"])
        self.assertEqual([r["observed_stage"] for r in rows["skill"]], ["bundle_cache_store"])
        self.assertEqual([r["explicitly_requested_inputs"] for r in rows["explicit"]], [1])
        self.assertEqual([r["same_recorded_dispatch_text"] for r in rows["workflow"]], [True])
        self.assertEqual([r["observed_version"] for r in rows["extension"]], [None])
        self.assertEqual([r["gap_after_exit"] for r in rows["e2e"]], [60.0])
        self.assertEqual([(r["failed_app_count"], r["pending_app_count"]) for r in rows["pr"]],
                         [(0, 1)])
        self.assertEqual([r["seq"] for r in rows["trace_events"]], list(range(1, 7)))
        self.assertEqual([r["id"] for r in rows["trace_task"]], [TASK])
        for key in ("delivery", "double", "leader"):
            self.assertEqual(rows[key], [], key)

    def test_all_time_global_is_the_union_of_independent_workspaces(self):
        # A task ID is supplied only for the two drill-down rules. No workspace
        # or time limit is passed to the global scan.
        global_rows = self._scan(task_id=TASK)
        for workspace in (FIRST, SECOND):
            scoped_rows = self._scan(workspace_id=workspace, task_id=TASK)
            for key, scoped in scoped_rows.items():
                if key == "inventory":
                    continue
                with self.subTest(workspace=workspace, rule=key):
                    self.assertTrue(all(row["workspace_id"] == workspace for row in scoped))
                    subset = [row for row in global_rows[key] if row["workspace_id"] == workspace]
                    self.assertCountEqual(subset, scoped)

        coverage = global_rows["coverage"]
        self.assertEqual({r["workspace_id"] for r in coverage}, {FIRST, SECOND})
        self.assertEqual(sum(r["attempts"] for r in coverage if r["workspace_id"] == FIRST), 9)
        self.assertEqual(sum(r["attempts"] for r in coverage if r["workspace_id"] == SECOND), 6)

        # Independent failure numerators and eligible denominators for the same
        # error type produce 1/8 for the first workspace and 2/3 for the second.
        self.assertCountEqual(
            [(r["workspace_id"], r["observed_stage"], r["matched_attempts_in_stage"],
              r["dispatched_attempts_in_cohort"]) for r in global_rows["skill"]],
            [(FIRST, "bundle_cache_store", 1, 8), (SECOND, "bundle_cache_store", 2, 3),
             (SECOND, "bundle_cache_store", 2, 3)],
        )
        self.assertCountEqual(
            [(r["workspace_id"], r["requested_skill_id"], r["explicitly_requested_inputs"])
             for r in global_rows["explicit"]],
            [(FIRST, "fixture-id", 1), (SECOND, "fixture-id", 2), (SECOND, "fixture-id", 2)],
        )
        self.assertCountEqual(
            [(r["workspace_id"], r["source_key"], r["unambiguous_attempts"]) for r in global_rows["extension"]],
            [(FIRST, "example", 4), (SECOND, "example", 1)],
        )
        # Same node, channel, version and extension in both workspaces. The
        # session timestamps interleave, but each predecessor must be tenant-local.
        self.assertCountEqual(
            [(r["workspace_id"], r["previous_session"], r["next_session"], r["gap_after_exit"])
             for r in global_rows["e2e"]],
            [(FIRST, fixture_id("session1"), fixture_id("session2"), 60.0),
             (SECOND, fixture_id("other-session1"), fixture_id("other-session2"), 90.0)],
        )


if __name__ == "__main__":
    unittest.main()
