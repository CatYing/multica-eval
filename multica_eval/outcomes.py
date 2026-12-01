"""Offline evaluation of reviewer labels and independent experiment trials."""

from __future__ import annotations

import csv
import math
from collections import defaultdict
from pathlib import Path
from statistics import mean

SKILL_COLUMNS = (
    "opportunity_id", "skill", "version", "selection_mode", "applicable",
    "available", "selected", "first_pass", "final_pass",
)
TRIAL_COLUMNS = ("case_id", "variant", "trial_id", "accepted", "elapsed_seconds")
_LABELS = {"": None, "unknown": None, "true": True, "1": True, "false": False, "0": False}


def _rows(path: Path, required: tuple):
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        try:
            headers = reader.fieldnames or []
            if len(set(headers)) != len(headers) or not set(required).issubset(headers):
                raise ValueError(f"{path}: CSV requires unique headers including {', '.join(required)}")
            for row in reader:
                if None in row or any(value is None for value in row.values()):
                    raise ValueError(f"{path}:{reader.line_num}: row length differs from header")
                yield reader.line_num, {field: row[field].strip() for field in required}
        except csv.Error as error:
            raise ValueError(f"{path}:{reader.line_num}: {error}") from error


def _label(value: str, field: str, line: int) -> bool | None:
    key = value.lower()
    if key not in _LABELS:
        raise ValueError(f"row {line}: {field} expects true, false, 1, 0 or unknown")
    return _LABELS[key]


def _ratio(values) -> dict:
    positive = negative = missing = 0
    for value in values:
        if value is None:
            missing += 1
        elif value:
            positive += 1
        else:
            negative += 1
    known = positive + negative
    eligible = known + missing
    return {
        "eligible": eligible, "known": known, "yes": positive, "no": negative,
        "unknown": missing, "rate_among_known": positive / known if known else None,
        "coverage": known / eligible if eligible else None,
    }


def _merge(rows: dict, key: tuple, incoming: dict, line: int) -> None:
    existing = rows.setdefault(key, {})
    for field, value in incoming.items():
        prior = existing.get(field)
        if prior is not None and value is not None and prior != value:
            raise ValueError(f"row {line}: conflicting {field} for {key!r}")
        if field not in existing or value is not None:
            existing[field] = value


def aggregate_skills(path: Path) -> dict:
    """Group distinct opportunities by skill, observed version and selection mode."""
    opportunities = {}
    row_count = 0
    for line, row in _rows(path, SKILL_COLUMNS):
        row_count += 1
        key = (row["opportunity_id"], row["skill"])
        if not all(key) or row["selection_mode"] not in {"natural", "explicit"}:
            raise ValueError(f"row {line}: opportunity_id, skill and natural/explicit selection_mode required")
        labels = {name: _label(row[name], name, line) for name in SKILL_COLUMNS[4:]}
        labels.update(version=row["version"] or None, selection_mode=row["selection_mode"])
        _merge(opportunities, key, labels, line)

    groups = defaultdict(list)
    for key, row in opportunities.items():
        if row["selected"] is True and row["available"] is False:
            raise ValueError(f"{key!r}: selected skill cannot be marked unavailable")
        if row["selected"] is not True and any(row[f] is not None for f in ("first_pass", "final_pass")):
            raise ValueError(f"{key!r}: skill-specific outcomes require confirmed selection")
        if row["first_pass"] is True and row["final_pass"] is False:
            raise ValueError(f"{key!r}: first-attempt success conflicts with no successful attempt")
        groups[(key[1], row["version"], row["selection_mode"])].append(row)

    results = []
    for skill, version, mode in sorted(groups, key=lambda k: (k[0], k[1] or "", k[2])):
        rows = groups[(skill, version, mode)]
        applicable = [r for r in rows if r["applicable"] is True]
        available = [r for r in applicable if r["available"] is True]
        selected = [r for r in applicable if r["selected"] is True]
        negatives = [r for r in rows if r["applicable"] is False and r["available"] is True]
        results.append({
            "skill": skill, "version": version, "selection_mode": mode, "opportunities": len(rows),
            "applicability": _ratio(r["applicable"] for r in rows),
            "availability": _ratio(r["available"] for r in applicable),
            "selection": _ratio(r["selected"] for r in available),
            "false_selection": _ratio(r["selected"] for r in negatives),
            "first_pass": _ratio(r["first_pass"] for r in selected),
            "final_pass": _ratio(r["final_pass"] for r in selected),
        })
    return {"input_rows": row_count, "opportunities": len(opportunities), "groups": results}


def _elapsed(value: str, line: int) -> float | None:
    if value.lower() in {"", "unknown"}:
        return None
    try:
        seconds = float(value)
    except ValueError:
        raise ValueError(f"row {line}: elapsed_seconds must be a nonnegative finite number") from None
    if seconds < 0 or not math.isfinite(seconds):
        raise ValueError(f"row {line}: elapsed_seconds must be a nonnegative finite number")
    return seconds


def _trial_summary(trials: list) -> dict:
    acceptance = _ratio(trial["accepted"] for trial in trials)
    elapsed = [trial["elapsed_seconds"] for trial in trials if trial["elapsed_seconds"] is not None]
    total = len(trials)
    return {
        "trials": total, "acceptance": acceptance,
        "acceptance_bounds": [acceptance["yes"] / total, (acceptance["yes"] + acceptance["unknown"]) / total],
        "elapsed_observed": len(elapsed),
        "mean_observed_elapsed_seconds": mean(elapsed) if elapsed else None,
    }


def compare_trials(path: Path) -> dict:
    """Pair by independent case. Each case gets one vote regardless of trial count."""
    trials = {}
    row_count = 0
    for line, row in _rows(path, TRIAL_COLUMNS):
        row_count += 1
        key = (row["case_id"], row["variant"], row["trial_id"])
        if not all(key) or row["variant"] not in {"baseline", "candidate"}:
            raise ValueError(f"row {line}: case_id, trial_id and baseline/candidate variant required")
        _merge(trials, key, {
            "accepted": _label(row["accepted"], "accepted", line),
            "elapsed_seconds": _elapsed(row["elapsed_seconds"], line),
        }, line)

    grouped = defaultdict(lambda: defaultdict(list))
    for (case_id, variant, _), trial in trials.items():
        grouped[case_id][variant].append(trial)

    cases, unmatched = [], {"baseline_only": [], "candidate_only": []}
    bounds, acceptance_deltas, elapsed_deltas = [], [], []
    for case_id, arms in sorted(grouped.items()):
        case = {"case_id": case_id, **{arm: _trial_summary(runs) for arm, runs in arms.items()}}
        cases.append(case)
        if len(arms) != 2:
            unmatched[next(iter(arms)) + "_only"].append(case_id)
            continue
        baseline, candidate = case["baseline"], case["candidate"]
        low_b, high_b = baseline["acceptance_bounds"]
        low_c, high_c = candidate["acceptance_bounds"]
        case["acceptance_delta_bounds"] = [low_c - high_b, high_c - low_b]
        bounds.append(case["acceptance_delta_bounds"])
        case["acceptance_delta"] = None
        if not baseline["acceptance"]["unknown"] and not candidate["acceptance"]["unknown"]:
            case["acceptance_delta"] = low_c - low_b
            acceptance_deltas.append(case["acceptance_delta"])
        case["elapsed_delta_seconds"] = None
        if all(arm["elapsed_observed"] == arm["trials"] for arm in (baseline, candidate)):
            case["elapsed_delta_seconds"] = candidate["mean_observed_elapsed_seconds"] - baseline["mean_observed_elapsed_seconds"]
            elapsed_deltas.append(case["elapsed_delta_seconds"])

    return {
        "input_rows": row_count, "distinct_trials": len(trials), "independent_cases": len(grouped),
        "matched_cases": len(bounds), "unmatched": unmatched,
        "fully_judged_pairs": len(acceptance_deltas),
        "mean_case_acceptance_delta": mean(acceptance_deltas) if acceptance_deltas else None,
        "mean_case_acceptance_delta_bounds": [mean(x) for x in zip(*bounds)] if bounds else None,
        "fully_timed_pairs": len(elapsed_deltas),
        "mean_case_elapsed_delta_seconds": mean(elapsed_deltas) if elapsed_deltas else None,
        "cases": cases,
    }
