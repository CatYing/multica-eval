"""Read-only PostgreSQL snapshots for the Multica diagnosis rules."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Sequence
from uuid import UUID

from .rules import RULES, Rule


def _timestamp(value: datetime | str, label: str) -> datetime:
    try:
        stamp = value if isinstance(value, datetime) else datetime.fromisoformat(
            value[:-1] + "+00:00" if value.endswith("Z") else value
        )
    except ValueError as exc:
        raise ValueError(f"{label} 需要带时区的 ISO 时间。") from exc
    if stamp.utcoffset() is None:
        raise ValueError(f"{label} 需要包含时区，例如 2026-11-01T00:00:00+08:00。")
    return stamp


def _uuid(value: UUID | str | None, label: str) -> UUID:
    try:
        return UUID(str(value))
    except ValueError as exc:
        raise ValueError(f"{label} 需要有效的 UUID。") from exc


def _json_value(value: Any) -> Any:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, timedelta):
        return value.total_seconds()
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    raise TypeError(f"不支持导出的 PostgreSQL 值类型 {type(value).__name__}")


def _open_database(dsn: str | None):
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise RuntimeError("数据库扫描需要 psycopg 3。请先从内网软件源或离线 wheel 安装数据库依赖。") from exc
    try:
        conn = psycopg.connect(dsn or "", row_factory=dict_row)
    except psycopg.Error as exc:
        # DSNs and server messages can contain credentials or private addresses.
        code = exc.sqlstate or type(exc).__name__
        raise RuntimeError(f"无法连接 PostgreSQL（{code}）。请检查 PG 连接设置及账号权限。") from None
    return conn, psycopg.Error


def _available_tables(conn: Any, rules: list[Rule]) -> set[str]:
    names = sorted({name for rule in rules for name in rule.required_tables})
    if not names:
        return set()
    sql = """
        SELECT name FROM unnest(%s::text[]) AS required(name)
        WHERE to_regclass(name) IS NOT NULL
    """
    with conn.cursor() as cur:
        cur.execute(sql, (names,))
        return {row["name"] for row in cur}


def _write_rows(conn: Any, rule: Rule, params: dict, file: Path) -> int:
    sql = (Path(__file__).parent / "queries" / rule.filename).read_text(encoding="utf-8")
    count = 0
    with conn.cursor(name=f"multica_eval_{rule.key}") as cur:
        cur.itersize = 512
        cur.execute(sql, params if rule.scope != "inventory" else None)
        with file.open("x", encoding="utf-8", newline="\n") as output:
            for row in cur:
                output.write(json.dumps(row, default=_json_value, ensure_ascii=False) + "\n")
                count += 1
    return count


def run_database(
    output_dir: Path,
    *,
    sections: Sequence[str],
    dsn: str | None = None,
    workspace_id: UUID | str | None = None,
    start_at: datetime | str | None = None,
    end_at: datetime | str | None = None,
    task_id: UUID | str | None = None,
) -> dict:
    """Write JSONL for successful rules into an existing fresh staging directory.

    All rules share a single repeatable-read, read-only transaction. Unavailable
    schemas are skipped and individual query errors are reported; connection or
    filesystem errors abort the run. The caller publishes the staging directory.
    """
    output_dir = Path(output_dir)
    if not sections:
        raise ValueError("至少需要选择一项诊断规则。")
    unknown = [key for key in sections if key not in RULES]
    if unknown:
        raise ValueError("未知规则 " + ", ".join(unknown))
    rules = [RULES[key] for key in dict.fromkeys(sections)]
    scopes = {rule.scope for rule in rules}
    params: dict[str, Any] = {}
    selected_workspace = _uuid(workspace_id, "workspace_id") if workspace_id is not None else None
    start = _timestamp(start_at, "start_at") if start_at is not None else None
    end = _timestamp(end_at, "end_at") if end_at is not None else None
    if start is not None and end is not None and end <= start:
        raise ValueError("end_at 必须晚于 start_at。")
    if scopes - {"inventory"}:
        params["workspace_id"] = selected_workspace
    if "task" in scopes:
        params["task_id"] = _uuid(task_id, "task_id")
    if "window" in scopes:
        # PostgreSQL's unbounded timestamp values keep the half-open predicates
        # and their treatment of NULL event timestamps identical in both modes.
        params["start_at"] = start or "-infinity"
        params["end_at"] = end or "infinity"

    if not output_dir.is_dir():
        raise ValueError("数据库输出目录必须为已创建的暂存目录。")
    for rule in rules:
        for suffix in (".jsonl", ".jsonl.partial"):
            if (output_dir / (rule.key + suffix)).exists():
                raise FileExistsError(f"已存在 {rule.key}{suffix}，请选择新的输出目录。")

    conn, db_error = _open_database(dsn)
    results = []
    try:
        with conn, conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            available = _available_tables(conn, rules)
            for rule in rules:
                item = {
                    "key": rule.key, "title": rule.title,
                    "evidence_level": rule.evidence_level,
                    "interpretation": rule.interpretation,
                    "rows": None, "file": None,
                }
                results.append(item)
                missing = sorted(set(rule.required_tables) - available)
                if missing:
                    item.update(status="skipped", reason="missing_tables", missing_tables=missing)
                    continue

                destination = output_dir / f"{rule.key}.jsonl"
                partial = output_dir / f"{rule.key}.jsonl.partial"
                try:
                    # A nested transaction is a SAVEPOINT; one incompatible
                    # table/column must not invalidate the remaining queries.
                    with conn.transaction():
                        count = _write_rows(conn, rule, params, partial)
                    partial.replace(destination)
                    item.update(status="ok", rows=count, file=destination.name)
                except db_error as exc:
                    state = exc.sqlstate or ""
                    if conn.closed or conn.broken or state.startswith("08"):
                        raise RuntimeError("扫描期间 PostgreSQL 连接中断，结果未完成。") from None
                    if state in {"42P01", "42703"}:
                        item.update(status="skipped", reason="schema_mismatch", sqlstate=state,
                                    detail=exc.diag.message_primary)
                    else:
                        item.update(status="error", reason="query_failed",
                                    sqlstate=state or type(exc).__name__)
                finally:
                    partial.unlink(missing_ok=True)
    except db_error as exc:
        code = exc.sqlstate or type(exc).__name__
        raise RuntimeError(f"PostgreSQL 事务未完成（{code}）。请核对连接及只读权限。") from None
    return {
        "workspace_scope": "single" if selected_workspace is not None else "all",
        "workspace_id": str(selected_workspace) if selected_workspace is not None else None,
        "start_at": start.isoformat() if start is not None and "window" in scopes else None,
        "end_at": end.isoformat() if end is not None and "window" in scopes else None,
        "task_id": str(params["task_id"]) if "task_id" in params else None,
        "isolation": "repeatable read, read only",
        "rules": results,
    }
