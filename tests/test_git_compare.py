import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from multica_eval.git_compare import compare_manifest


@unittest.skipUnless(shutil.which("git"), "requires git")
class GitCompareTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.repo = self.directory / "example"
        self.repo.mkdir()
        self.git("init", "-q")
        self.manifest = self.directory / "manifest.json"

    def git(self, *args, data=b""):
        env = dict(os.environ, GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.org",
                   GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.org")
        return subprocess.run(["git", "-C", str(self.repo), *args], input=data,
                              env=env, capture_output=True, check=True).stdout.strip()

    def tree(self, files):
        # mktree/hash-object make independent snapshots without checkout or a moving branch.
        records = []
        for name, value in files.items():
            mode, content = value if isinstance(value, tuple) else ("100644", value)
            blob = self.git("hash-object", "-w", "--stdin", data=content.encode())
            records.append(mode.encode() + b" blob " + blob + b"\t" + name.encode() + b"\0")
        return self.git("mktree", "-z", data=b"".join(records)).decode()

    def compare(self, rows):
        self.manifest.write_text(json.dumps({"repositories": rows}), encoding="utf-8")
        return compare_manifest(self.manifest)

    def entry(self, base, agent, parent, landed):
        return dict(issue="US-1", repo="api", path="example",
                    base=base, agent=agent, target_parent=parent, landed=landed)

    def test_compare_delta_against_integration_parent(self):
        before = {"edited": "old", "dropped": "old", "removed": "old", "drift": "old",
                  "executable": "program", "tab\tnewline\nname": "old"}
        base = self.tree(before)
        proposed = dict(before, edited="agent", dropped="proposal", drift="proposal",
                        **{"tab\tnewline\nname": "new", "executable": ("100755", "program")})
        del proposed["removed"]
        proposed["new_file"] = "agent"
        agent = self.git("commit-tree", self.tree(proposed), "-m", "handoff").decode()
        target_files = dict(before, drift="unrelated", main_only="already present")
        parent = self.tree(target_files)
        final = dict(target_files, edited="reviewed", drift="proposal", added_later="later",
                     new_file="agent", **{"tab\tnewline\nname": "new"})
        del final["removed"]
        landed = self.tree(final)
        res = self.compare([self.entry(base, agent, parent, landed)])
        statuses = {f["path"]: f["classification"] for f in res["repositories"][0]["files"]}
        self.assertEqual(statuses, {
            "edited": "rewritten", "dropped": "omitted", "executable": "omitted",
            "removed": "retained_exact", "drift": "baseline_drift",
            "tab\tnewline\nname": "retained_exact", "new_file": "retained_exact",
            "added_later": "landing_only",
        })
        self.assertEqual(res["issues"]["US-1"]["counts"]["retained_exact"], 3)

    def test_absent_or_invalid_snapshots_do_not_hide_other_repos(self):
        empty = self.tree({})
        good = self.entry(empty, empty, empty, empty)
        rows = [good, {**good, "repo": "missing", "agent": None},
                {**good, "repo": "absent", "agent": "e" * len(empty)},
                {**good, "repo": "bad", "base": "--help"}]
        res = self.compare(rows)
        self.assertEqual(res["issues"]["US-1"]["compared_repos"], 1)
        self.assertEqual(res["issues"]["US-1"]["unknown_repos"], 3)
        self.assertEqual([r.get("reason") for r in res["repositories"]],
                         [None, "missing_snapshot", "snapshot_unavailable_locally", "invalid_object_id"])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.compare([good, good])

    def test_directory_does_not_select_an_enclosing_repo(self):
        empty = self.tree({})
        nested = self.repo / "not-a-repo"
        nested.mkdir()
        row = {**self.entry(empty, empty, empty, empty), "path": str(nested)}
        self.assertEqual(self.compare([row])["repositories"][0]["reason"], "unreadable_repository")
