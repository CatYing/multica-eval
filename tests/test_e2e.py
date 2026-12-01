import json
import tempfile
import unittest
from pathlib import Path

from multica_eval.e2e import analyze_e2e


def mark(activity="开发", sub="编码", skill="helper"):
    return "[E2E-STAGE] " + json.dumps({"activity": activity, "sub": sub, "skill": skill}, ensure_ascii=False)


class E2ETest(unittest.TestCase):
    def analyze(self, records, **options):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "session.jsonl")
            with path.open("wb") as stream:
                for value in records:
                    if isinstance(value, bytes):
                        stream.write(value + b"\n")
                    else:
                        stream.write(json.dumps(value, ensure_ascii=False).encode() + b"\n")
            return analyze_e2e(path, **options)

    def test_reports_and_candidates_and_envelopes(self):
        text = mark()
        result = self.analyze([
            {"role": "assistant", "id": "message-1", "content": text},
            {"type": "assistant", "message": {"role": "assistant", "id": "message-2",
                                             "content": [{"type": "text", "text": text}]}},
            {"type": "assistant", "message": {"role": "assistant", "id": "message-2",
                                             "content": [{"type": "text", "text": text}]}},
            {"type": "response_item", "payload": {"type": "message", "role": "assistant",
                                                  "content": [{"type": "output_text", "text": text}]}},
            {"role": "assistant", "content": mark(activity="测试", skill=["verify", "verify"])},
        ])
        self.assertEqual(result["self_reported_skills"], {"helper": 3, "verify": 1})
        self.assertEqual(result["counts"]["duplicates"], 1)
        self.assertEqual(result["counts"]["accepted_without_id"], 2)
        self.assertEqual(result["stage_stay_candidates"], [
            {"activity": "开发", "sub": "编码", "first_line": 1, "last_line": 4, "reports": 3}])

    def test_no_history_user_system_or_tool_text(self):
        other = mark(activity="不应解析")
        result = self.analyze([
            {"role": "user", "content": other},
            {"role": "system", "content": other},
            {"type": "history", "message": {"role": "assistant", "content": other}},
            {"type": "assistant", "isReplay": True, "message": {"role": "assistant", "content": other}},
            {"role": "assistant", "content": [{"type": "tool_result", "content": other},
                                              {"type": "tool_use", "text": other}]},
            {"role": "assistant", "content": "CREDENTIAL-NOT-EXPORTED\n" + "```json\n" + other + "\n```\n> " + other},
            {"type": "response_item", "payload": {"type": "function_call_output", "output": other}},
        ])
        self.assertEqual(result["counts"]["accepted_self_reports"], 0)
        exported = json.dumps(result, ensure_ascii=False)
        self.assertNotIn("CREDENTIAL", exported)
        self.assertNotIn("不应解析", exported)

    def test_invalid_and_ambiguous_records(self):
        result = self.analyze([b"\xff", b"", 3, {"role": "assistant", "content": mark() + "\n" + mark()},
                               {"role": "assistant", "content": "[E2E-STAGE] []"},
                               {"role": "assistant", "content": "[E2E-STAGE] {"},
                               {"role": "assistant", "content": '[E2E-STAGE] {"activity":"测试"}'}])
        counts = result["counts"]
        self.assertEqual((counts["lines"], counts["blank"], counts["invalid_json"], counts["invalid_record"]), (7, 1, 1, 1))
        self.assertEqual(counts["invalid_or_ambiguous_marker"], 3)
        self.assertEqual(result["stages"], [{"activity": "测试", "sub": "", "reported_replies": 1}])

    def test_require_role_and_explicit_field_paths(self):
        result = self.analyze([{"event": {"actor": "user", "body": mark("用户提供的示例")}},
                               {"event": {"actor": "assistant", "body": mark("校验")}},
                               {"event": {"type": "replay", "actor": "assistant", "body": mark("重放")}},
                               {"event": {"body": mark("未知角色")}}],
                              role_path="event.actor", text_path="event.body")
        self.assertEqual(result["stages"][0]["activity"], "校验")
        self.assertEqual(result["counts"]["accepted_self_reports"], 1)
        self.assertEqual(result["counts"]["unrecognized"], 1)
        with self.assertRaises(ValueError):
            self.analyze([], text_path="event.body")

    def test_session_user_and_missing_observation_break_streak(self):
        messages = []
        for index, sid in enumerate(("x", "x", "y", "y")):
            messages.append({"role": "assistant", "content": mark(), "session_id": sid, "id": str(index % 2)})
        messages.extend([{"role": "user", "content": "change objective"},
                         {"role": "assistant", "content": mark()},
                         {"role": "assistant", "content": "no stage reported"},
                         {"role": "assistant", "content": mark()}])
        result = self.analyze(messages)
        self.assertEqual(result["stage_stay_candidates"], [])
        self.assertEqual(result["counts"]["accepted_self_reports"], 6)
