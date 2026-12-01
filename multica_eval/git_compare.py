"""Compare immutable snapshots in local repositories without touching the worktree."""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections import Counter
from pathlib import Path


SNAPSHOTS = ("base", "agent", "target_parent", "landed")
OBJECT_ID = re.compile(r"(?:[a-fA-F0-9]{40}|[a-fA-F0-9]{64})\Z")


def _git(repo: Path, *args: str) -> bytes:
    env = os.environ.copy()
    # A caller running inside a Git hook may otherwise redirect -C to another repo.
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
                 "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"):
        env.pop(name, None)
    env.update({
        "GIT_CEILING_DIRECTORIES": str(repo.parent),
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_ALLOW_PROTOCOL": "",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_NO_REPLACE_OBJECTS": "1",
    })
    return subprocess.run(
        ["git", "-C", str(repo), *args], env=env, capture_output=True, check=True
    ).stdout


def _changes(repo: Path, before: str, after: str) -> dict[bytes, dict]:
    if before == after:
        return {}
    # -z preserves unusual filenames, --no-renames keeps matching deterministic.
    raw = _git(repo, "diff-tree", "--raw", "--no-abbrev", "--no-commit-id", "-r",
               "-z", "--no-renames", "--no-ext-diff", "--no-textconv",
               "--ignore-submodules=none", before, after, "--")
    records = raw.split(b"\0")
    if records.pop() != b"" or len(records) % 2:
        raise ValueError("git returned an invalid diff-tree record")
    changes = {}
    for header, name in zip(records[::2], records[1::2]):
        old_mode, new_mode, old_id, new_id, change = header[1:].decode("ascii").split()
        changes[name] = {
            "change": change,
            "before": {"mode": old_mode, "oid": old_id} if old_mode != "000000" else None,
            "after": {"mode": new_mode, "oid": new_id} if new_mode != "000000" else None,
        }
    return changes


def _compare_repo(row: dict, directory: Path) -> dict:
    result = {"issue": row["issue"], "repo": row["repo"], "status": "unknown"}
    missing = [key for key in SNAPSHOTS if not row.get(key)]
    if missing:
        return {**result, "reason": "missing_snapshot", "fields": missing}
    invalid = [key for key in SNAPSHOTS if not isinstance(row[key], str)
               or not OBJECT_ID.fullmatch(row[key])]
    if invalid:
        return {**result, "reason": "invalid_object_id", "fields": invalid}

    repo = (directory / row["path"]).resolve()
    if not repo.is_dir():
        return {**result, "reason": "repository_directory_missing"}
    try:
        _git(repo, "rev-parse", "--git-dir")
    except subprocess.CalledProcessError:
        return {**result, "reason": "unreadable_repository"}
    trees = {}
    for key in SNAPSHOTS:
        try:
            tree = _git(repo, "rev-parse", "--verify", f"{row[key]}^{{tree}}")
        except subprocess.CalledProcessError:
            return {**result, "reason": "snapshot_unavailable_locally", "fields": [key]}
        trees[key] = tree.decode("ascii").strip()
    try:
        ai = _changes(repo, trees["base"], trees["agent"])
        landed = _changes(repo, trees["target_parent"], trees["landed"])
        drift = _changes(repo, trees["base"], trees["target_parent"])
    except subprocess.CalledProcessError:
        return {**result, "reason": "snapshot_diff_unavailable_locally", "trees": trees}

    files = []
    for name in sorted(ai.keys() | landed.keys()):
        proposed, integrated = ai.get(name), landed.get(name)
        if name in drift:
            classification = "baseline_drift"
        elif proposed is None:
            classification = "landing_only"
        elif integrated is None:
            classification = "omitted"
        elif proposed["after"] == integrated["after"]:
            classification = "retained_exact"
        else:
            classification = "rewritten"
        file = {
            "classification": classification, "agent_change": proposed,
            "landed_change": integrated,
        }
        try:
            file["path"] = name.decode("utf-8")
        except UnicodeDecodeError:
            file["path"] = name.decode("utf-8", "backslashreplace")
            file["path_bytes_hex"] = name.hex()
        if name in drift:
            file["baseline_change"] = drift[name]
        files.append(file)
    return {
        **result, "status": "compared", "trees": trees, "files": files,
        "counts": dict(Counter(f["classification"] for f in files)),
    }


def compare_manifest(path: Path) -> dict:
    """Compare B→A with target_parent→landed per repository listed for an issue."""
    path = Path(path)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    rows = manifest.get("repositories") if isinstance(manifest, dict) else None
    if not isinstance(rows, list) or not rows:
        raise ValueError("manifest.repositories must be a non-empty list")

    repos, issues, seen = [], {}, set()
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or any(
            not isinstance(row.get(key), str) or not row[key].strip() or "\0" in row[key]
            for key in ("issue", "repo", "path")
        ):
            raise ValueError(f"repositories[{index}] needs non-empty issue, repo and path")
        identity = (row["issue"], row["repo"])
        if identity in seen:
            raise ValueError(f"duplicate (issue, repo) in manifest: {identity!r}")
        seen.add(identity)
        result = _compare_repo(row, path.parent)
        repos.append(result)
        totals = issues.setdefault(row["issue"], {
            "listed_repos": 0, "compared_repos": 0, "unknown_repos": 0, "counts": Counter(),
        })
        totals["listed_repos"] += 1
        totals[f"{result['status']}_repos"] += 1
        totals["counts"].update(result.get("counts", {}))
    for totals in issues.values():
        totals["counts"] = dict(totals["counts"])
    return {"repositories": repos, "issues": issues}
