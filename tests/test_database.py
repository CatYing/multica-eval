import json
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

from multica_eval.database import run_database
from multica_eval.rules import RULES


class DatabaseError(Exception):
    def __init__(self, sqlstate):
        self.sqlstate = sqlstate
        self.diag = SimpleNamespace(message_primary="column old_field does not exist")


class Connection:
    """Mimic server-side streaming and recovery through nested savepoints."""

    closed = False
    broken = False

    def __init__(self, available, responses):
        self.available = set(available)
        self.responses = responses
        self.transactions = []
        self.executions = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.closed = True

    def execute(self, statement):
        self.executions.append((None, statement, None))

    @contextmanager
    def transaction(self):
        self.transactions.append("enter")
        try:
            yield
        except Exception:
            self.transactions.append("rollback")
            raise
        else:
            self.transactions.append("commit")

    @contextmanager
    def cursor(self, name=None):
        connection = self

        class Cursor:
            def execute(self, sql, params):
                connection.executions.append((name, sql, params))
                if name is None:
                    self.rows = [{"name": key} for key in params[0] if key in connection.available]
                else:
                    self.rows = connection.responses[name[len("multica_eval_"):]]

            def __iter__(self):
                for row in self.rows:
                    if isinstance(row, Exception):
                        raise row
                    yield row

        yield Cursor()


class DatabaseScanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        self.params = dict(workspace_id="00000000-0000-0000-0000-000000000001",
                           start_at="2026-11-01T00:00:00+08:00",
                           end_at="2026-12-01T00:00:00+08:00")

    def test_transaction_recovers_and_partial_file_does_not_leak(self):
        needed = RULES["coverage"].required_tables + RULES["retry"].required_tables
        conn = Connection(needed, {
            "coverage": [{"sensitive": "partial contents"}, DatabaseError("42703")],
            "retry": [{"id": UUID(int=5), "cost": Decimal(9),
                       "elapsed": timedelta(seconds=1.5),
                       "time": datetime(2026, 12, 1, tzinfo=timezone.utc)}],
        })
        with patch("multica_eval.database._open_database", return_value=(conn, DatabaseError)):
            result = run_database(self.directory, sections=["e2e", "coverage", "retry"], **self.params)
        skipped, incompatible, success = result["rules"]
        self.assertEqual(skipped["missing_tables"], ["e2e_session"])
        self.assertEqual(incompatible["reason"], "schema_mismatch")
        self.assertEqual(success["rows"], 1)
        self.assertEqual([p.name for p in self.directory.iterdir()], ["retry.jsonl"])
        row = json.loads((self.directory / "retry.jsonl").read_text())
        self.assertEqual((row["cost"], row["elapsed"], row["id"]), (9, 1.5, str(UUID(int=5))))
        self.assertIn("READ ONLY", conn.executions[0][1])
        self.assertIn("REPEATABLE READ", conn.executions[0][1])
        self.assertIn("rollback", conn.transactions)
        self.assertEqual([event[0] for event in conn.executions[2:]],
                         ["multica_eval_coverage", "multica_eval_retry"])

    def test_empty_trace_uses_only_workspace_and_task(self):
        conn = Connection(RULES["trace_events"].required_tables, {"trace_events": []})
        with patch("multica_eval.database._open_database", return_value=(conn, DatabaseError)):
            summary = run_database(self.directory, sections=["trace_events"],
                                   workspace_id=UUID(int=1), task_id=UUID(int=2))
        self.assertEqual(summary["rules"][0]["rows"], 0)
        self.assertEqual((self.directory / "trace_events.jsonl").read_bytes(), b"")
        self.assertEqual(conn.executions[-1][2], {"workspace_id": UUID(int=1), "task_id": UUID(int=2)})

    def test_full_history_and_one_sided_windows(self):
        cases = [({}, "-infinity", "infinity"),
                 ({"start_at": self.params["start_at"]}, datetime.fromisoformat(self.params["start_at"]), "infinity"),
                 ({"end_at": self.params["end_at"]}, "-infinity", datetime.fromisoformat(self.params["end_at"]))]
        for args, lower, upper in cases:
            with self.subTest(args=args), tempfile.TemporaryDirectory() as directory:
                conn = Connection(RULES["coverage"].required_tables, {"coverage": []})
                with patch("multica_eval.database._open_database", return_value=(conn, DatabaseError)):
                    result = run_database(Path(directory), sections=["coverage"], **args)
                self.assertEqual(conn.executions[-1][2], {"workspace_id": None, "start_at": lower, "end_at": upper})
                self.assertEqual(result["workspace_scope"], "all")
                self.assertIsNone(result["workspace_id"])
                self.assertEqual(result["start_at"], args.get("start_at"))
                self.assertEqual(result["end_at"], args.get("end_at"))

    def test_global_trace_still_requires_task(self):
        with patch("multica_eval.database._open_database") as opener, self.assertRaisesRegex(ValueError, "task_id"):
            run_database(self.directory, sections=["trace_task"])
        opener.assert_not_called()

    def test_invalid_inputs_and_existing_report_never_connect(self):
        with patch("multica_eval.database._open_database") as opener:
            for changes in [
                {"workspace_id": "xx"}, {"end_at": self.params["start_at"]},
                {"start_at": "2026-11-01"}, {"start_at": "broken"},
            ]:
                with self.subTest(changes=changes), self.assertRaises(ValueError):
                    run_database(self.directory, sections=["coverage"], **{**self.params, **changes})
            (self.directory / "inventory.jsonl").write_text("previous")
            with self.assertRaises(FileExistsError):
                run_database(self.directory, sections=["inventory"])
            opener.assert_not_called()

    def test_connection_loss_during_fetch_stops_export(self):
        conn = Connection([], {"inventory": [{"ok": True}, DatabaseError("08006")]})
        with patch("multica_eval.database._open_database", return_value=(conn, DatabaseError)):
            with self.assertRaisesRegex(RuntimeError, "连接中断"):
                run_database(self.directory, sections=["inventory"])
        self.assertEqual(list(self.directory.iterdir()), [])
