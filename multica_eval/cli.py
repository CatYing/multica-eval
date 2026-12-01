"""Command line entry points for Multica evaluation."""
from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .database import run_database
from .e2e import analyze_e2e
from .git_compare import compare_manifest
from .outcomes import SKILL_COLUMNS, aggregate_skills, compare_trials
from .rules import RULES


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="multica-eval", description="Multica 执行轨迹诊断与离线评测")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("rules", help="列出诊断规则和证据说明")
    scan = commands.add_parser("scan", help="只读扫描 PostgreSQL，生成诊断目录")
    scan.add_argument("--rules", nargs="+", choices=[*RULES, "all", "trace"],
                      default=["all"], help="默认 all，执行盘点和全部批量诊断。trace 需 --task-id")
    scan.add_argument("--workspace", help="可选，只扫描指定工作区。默认扫描所有可见工作区")
    scan.add_argument("--start", help="可选，含起点，带时区。默认无时间下限")
    scan.add_argument("--end", help="可选，不含终点，带时区。默认无时间上限")
    scan.add_argument("--task-id", help="需要复核的任务 UUID")
    scan.add_argument("--out", required=True, type=Path, help="新建输出目录")
    for command, description in [
        ("skill-rates", "根据人工核验 CSV 计算技能选用率、验收率和覆盖"),
        ("compare-trials", "按独立案例配对比较 baseline/candidate CSV"),
        ("git-compare", "从 manifest 对比本地单仓/多仓任务快照与合入"),
    ]:
        sub = commands.add_parser(command, help=description)
        sub.add_argument("input", type=Path)
    e2e = commands.add_parser("e2e-log", help="分析本地桌面会话 JSONL 中的阶段自报")
    e2e.add_argument("input", type=Path)
    e2e.add_argument("--role-path")
    e2e.add_argument("--text-path")
    return parser


def _sections(names: list[str]) -> list[str]:
    sections = []
    for name in names:
        if name == "all":
            sections.extend(k for k, rule in RULES.items() if rule.scope != "task")
        elif name == "trace":
            sections.extend(("trace_task", "trace_events"))
        else:
            sections.append(name)
    return list(dict.fromkeys(sections))


def _review_queue(directory: Path) -> None:
    explicit = directory / "explicit.jsonl"
    if not explicit.exists():
        return
    with explicit.open(encoding="utf-8") as src, (directory / "skill_review.csv").open(
        "x", encoding="utf-8", newline=""
    ) as out:
        writer = csv.DictWriter(out, fieldnames=(*SKILL_COLUMNS, "workspace_id"))
        writer.writeheader()
        for line in src:
            row = json.loads(line)
            writer.writerow({"opportunity_id": row["input_task_id"], "skill": row["requested_skill_id"],
                             "selection_mode": "explicit", "workspace_id": row["workspace_id"]})


def _report(directory: Path, result: dict) -> None:
    (directory / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    scope = result["workspace_id"] or "全部可见工作区"
    window = f"[{result['start_at'] or '无下限'}, {result['end_at'] or '无上限'})"
    lines = ["# Multica 执行诊断", "", f"工作区：{scope}。时间窗口：{window}。",
             "", "行数是各规则的输出规模，单位随规则而异。候选需回到对应 task、评论或工具序号复核。",
             "", "| 规则 | 状态 | 行数 | 证据与判读 |", "|---|---|---:|---|"]
    for rule in result["rules"]:
        rows = rule["rows"] if rule["rows"] is not None else "—"
        detail = rule["interpretation"] if rule["status"] == "ok" else json.dumps(
            {k: v for k, v in rule.items() if k in ("reason", "missing_tables", "sqlstate")}, ensure_ascii=False
        )
        lines.append(f"| {rule['title']} | {rule['status']} | {rows} | {detail} |")
    (directory / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _scan(args: argparse.Namespace) -> int:
    target = args.out.absolute()
    if target.exists() or target.is_symlink():
        raise ValueError(f"输出目录已存在：{target}。请指定新目录。")
    target.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".multica-eval-", dir=target.parent))
    try:
        result = run_database(stage, sections=_sections(args.rules), workspace_id=args.workspace,
                              start_at=args.start, end_at=args.end, task_id=args.task_id,
                              dsn=os.environ.get("MULTICA_DATABASE_URL"))
        result["version"] = __version__
        result["exported_at"] = datetime.now(timezone.utc).isoformat()
        _review_queue(stage)
        _report(stage, result)
        stage.rename(target)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    statuses = [rule["status"] for rule in result["rules"]]
    print(f"{target}（完成 {statuses.count('ok')}，跳过 {statuses.count('skipped')}，错误 {statuses.count('error')}）")
    return 3 if "error" in statuses or "ok" not in statuses else 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "rules":
            for rule in RULES.values():
                print(f"{rule.key:13} {rule.title} [{rule.evidence_level}]\n              {rule.interpretation}")
            return 0
        if args.command == "scan":
            return _scan(args)
        if args.command == "e2e-log":
            data = analyze_e2e(args.input, role_path=args.role_path, text_path=args.text_path)
        else:
            actions = {"skill-rates": aggregate_skills, "compare-trials": compare_trials, "git-compare": compare_manifest}
            data = actions[args.command](args.input)
        print(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False))
        return 0
    except (OSError, ValueError, RuntimeError) as error:
        print(f"multica-eval: {error}", file=sys.stderr)
        return 2
