"""Count assistant-reported E2E stages in one local CodeAgent JSONL transcript."""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

MARKER = "[E2E-STAGE]"
STAY_THRESHOLD = 3
MESSAGE_TYPES = {"", "message", "assistant", "user", "system", "tool"}
IGNORED_TYPES = {"history", "replay", "snapshot", "conversation", "tool_result", "tool_use"}
REPLAY_FLAGS = ("isReplay", "is_replay", "replay", "isSidechain", "is_sidechain")
NOT_ASSISTANT = {"user", "human", "system", "developer", "tool", "tool_result"}


def _read_path(record, dotted):
    for part in dotted.split("."):
        if not isinstance(record, dict):
            return None
        record = record.get(part)
    return record


def _message(record, text_path, role_path):
    """Only inspect a known, single message envelope or explicitly selected fields."""
    kind = record.get("type", "")
    if not isinstance(kind, str) or kind in IGNORED_TYPES or any(record.get(k) for k in REPLAY_FLAGS):
        return "ignored", None, None
    if record.get("role") in ("user", "system", "developer", "tool") or kind in NOT_ASSISTANT:
        role = record.get("role") if record.get("role") in ("user", "system", "developer", "tool") else kind
        return role, None, None
    if text_path:
        for path in (role_path, text_path):
            parent = record
            for component in path.split(".")[:-1]:
                if not isinstance(parent, dict):
                    break
                parent = parent.get(component)
                if isinstance(parent, dict):
                    parent_type = parent.get("type")
                    if ((isinstance(parent_type, str) and parent_type in IGNORED_TYPES)
                            or any(parent.get(k) for k in REPLAY_FLAGS)):
                        return "ignored", None, None
                    parent_role = parent.get("role")
                    if isinstance(parent_role, str) and parent_role in NOT_ASSISTANT:
                        return parent_role, None, None
        role = _read_path(record, role_path)
        content = _read_path(record, text_path)
        msg = record
    else:
        if kind == "response_item":
            msg = record.get("payload")
            if not isinstance(msg, dict) or msg.get("type") != "message":
                return "ignored", None, None
        elif kind in MESSAGE_TYPES:
            msg = record.get("message", record)
            if not isinstance(msg, dict):
                return "unrecognized", None, None
        else:
            return "unrecognized", None, None
        if any(msg.get(k) for k in REPLAY_FLAGS):
            return "ignored", None, None
        role = msg.get("role", kind)
        content = msg.get("content")
    if not isinstance(role, str) or role not in NOT_ASSISTANT | {"assistant"}:
        return "unrecognized", None, None
    message_id = msg.get("id") or record.get("message_id") or record.get("uuid")
    return role, content, message_id if isinstance(message_id, str) else None


def _stage_lines(content):
    if isinstance(content, str):
        chunks = [content]
    elif isinstance(content, list):
        chunks = [b["text"] for b in content if isinstance(b, dict)
                  and b.get("type") in ("text", "output_text") and isinstance(b.get("text"), str)]
    else:
        chunks = []
    if not chunks:
        return None
    values = []
    fence = ""
    for line in "\n".join(chunks).splitlines():
        if line.startswith(("    ", "\t")):
            continue
        line = line.strip()
        if fence:
            if line.startswith(fence) and not line.strip(fence[0]).strip():
                fence = ""
            continue
        match = re.match(r"^(`{3,}|~{3,})", line)
        if match:
            fence = match.group(1)
        elif line.startswith(MARKER):
            try:
                obj = json.loads(line[len(MARKER):].strip())
            except (ValueError, RecursionError):
                obj = None
            values.append(_parse_stage(obj))
    return values


def _parse_stage(obj):
    if not isinstance(obj, dict):
        return None
    def label(value):
        return isinstance(value, str) and len(value) <= 160 and value.isprintable()

    activity = obj.get("activity")
    sub = obj.get("sub")
    if sub is None:
        sub = ""
    skills = obj.get("skill")
    if not label(activity) or not activity.strip() or not label(sub):
        return None
    if skills in (None, ""):
        skills = []
    elif isinstance(skills, str):
        skills = [skills]
    if not isinstance(skills, list) or not all(label(s) and s.strip() for s in skills):
        return None
    return (activity.strip(), sub.strip()), set(s.strip() for s in skills)


def analyze_e2e(path: Path, *, text_path: str | None = None, role_path: str | None = None) -> dict:
    """Flag three successive stage reports. Deduplicate stable IDs when available."""
    if bool(text_path) != bool(role_path):
        raise ValueError("text_path 和 role_path 需成对指定，例如 event.content 和 event.role")
    for dotted in (text_path, role_path):
        if dotted is not None and not re.fullmatch(r"[\w-]+(?:\.[\w-]+)*", dotted):
            raise ValueError("字段路径须为点分隔的对象键，例如 message.content")
    counts = dict.fromkeys((
        "lines", "blank", "invalid_json", "invalid_record", "ignored", "unrecognized",
        "non_assistant", "assistant_records", "without_text", "without_marker",
        "invalid_or_ambiguous_marker", "duplicates", "accepted_self_reports", "accepted_without_id",
    ), 0)
    by_stage, by_skill = Counter(), Counter()
    seen, candidates = set(), []
    stage, start, end, length = None, 0, 0, 0
    session = ""

    def finish_span():
        if length >= STAY_THRESHOLD:
            candidates.append({"activity": stage[0], "sub": stage[1], "first_line": start,
                               "last_line": end, "reports": length})

    with Path(path).open("rb") as src:
        for line_no, raw in enumerate(src, 1):
            counts["lines"] += 1
            if not raw.strip():
                counts["blank"] += 1
                continue
            try:
                record = json.loads(raw.decode("utf-8-sig" if line_no == 1 else "utf-8"))
            except (ValueError, RecursionError):
                record = None
                counts["invalid_json"] += 1
                finish_span()
                length = 0
                continue
            if not isinstance(record, dict):
                counts["invalid_record"] += 1
                finish_span()
                length = 0
                continue
            sid = record.get("session_id") or record.get("sessionId")
            if record.get("type") == "session_meta" and isinstance(record.get("payload"), dict):
                sid = record["payload"].get("id", sid)
            if isinstance(sid, str) and sid and sid != session:
                finish_span()
                length, session = 0, sid
            role, content, message_id = _message(record, text_path, role_path)
            if role in ("ignored", "unrecognized"):
                counts[role] += 1
                continue
            if role != "assistant":
                counts["non_assistant"] += 1
                if role in ("user", "human", "system", "developer"):
                    finish_span()
                    length = 0
                continue
            counts["assistant_records"] += 1
            if message_id and (session, message_id) in seen:
                counts["duplicates"] += 1
                continue
            marks = _stage_lines(content)
            if marks is None or len(marks) != 1 or marks[0] is None:
                cause = "without_text" if marks is None else ("without_marker" if not marks else "invalid_or_ambiguous_marker")
                counts[cause] += 1
                finish_span()
                length = 0
                continue
            if message_id:
                seen.add((session, message_id))
            else:
                counts["accepted_without_id"] += 1
            next_stage, skills = marks[0]
            if not length or stage != next_stage:
                finish_span()
                stage, start, length = next_stage, line_no, 0
            length, end = length + 1, line_no
            counts["accepted_self_reports"] += 1
            by_stage[stage] += 1
            by_skill.update(skills)
    finish_span()
    return {
        "counts": counts,
        "stages": [{"activity": a, "sub": s, "reported_replies": n}
                   for (a, s), n in sorted(by_stage.items())],
        "self_reported_skills": dict(sorted(by_skill.items())),
        "stay_candidate_threshold": STAY_THRESHOLD,
        "stage_stay_candidates": candidates,
        "interpretation": "阶段和技能名称来自 Agent 自报。停留片段请按行号关联工具返回、依赖和产物变化，再判定循环或技能验收结果。",
    }
