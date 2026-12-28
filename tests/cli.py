"""Exercise the release binary with python3 tests/cli.py ./coroner."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


BINARY = Path(sys.argv.pop(1)).resolve()


def git(cwd, *args):
    subprocess.run(["/usr/bin/git", "-c", "user.name=fixture", "-c", "user.email=t@example.org",
                    "-c", "commit.gpgSign=false", "-c", "core.hooksPath=/dev/null", *args],
                   cwd=cwd, check=True, timeout=20, env={"HOME": str(cwd), "PATH": "/usr/bin:/bin"})


def snapshot(root):
    files = {}
    for path in [root, *root.rglob("*")]:
        stat = path.stat()
        files[path] = (stat.st_mode, stat.st_ctime_ns, path.read_bytes() if path.is_file() else None)
    return files


class Contract(unittest.TestCase):
    def invoke(self, *args, code=0, stdout=subprocess.PIPE):
        result = subprocess.run(
            [BINARY, *args], stdin=subprocess.DEVNULL, stdout=stdout,
            stderr=subprocess.PIPE, text=True, timeout=180,
        )
        self.assertEqual(result.returncode, code, (args, result.stderr, result.stdout))
        return result

    def output(self, *args):
        result = self.invoke(*args)
        self.assertEqual(result.stderr, "")
        data = json.loads(result.stdout)
        self.assertIsInstance(data, dict)
        return data

    def scan(self, *roots):
        data = self.output(*roots)
        schema = self.output("--schema")
        self.assertEqual(set(data), set(schema["required"]))
        for row in data["targets"]:
            self.assertEqual(set(row), set(schema["$defs"]["target"]["required"]))
        self.assertEqual(data["version"], 1)
        self.assertIsNone(data["selection"])
        self.assertEqual(data["roots"], list(map(str, roots)))
        self.assertEqual(data["coverage"]["checks"], "partial" if any(
            i["code"] in ("check_failed", "ambiguous_path") for i in data["issues"]
        ) else "complete")
        for row in data["targets"]:
            if row["in_use_by"] is None:
                self.assertTrue(any(i["check"] == "in_use_by" for i in data["issues"]))
        if data["local_snapshots"] is None:
            self.assertIn(dict(check="local_snapshots", code="check_failed", path=None), data["issues"])
        return data

    def test_order(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            a, z = [Path(tmp).resolve() / name for name in ("a", "z")]
            a.mkdir()
            z.mkdir()
            report = self.scan(z, a)
            self.assertEqual([row["path"] for row in report["targets"]], [str(a), str(z)])
            self.assertEqual(report["coverage"]["walk"], "complete")
            self.assertEqual(report["coverage"]["borrowers"], "complete")
            for row in report["targets"]:
                self.assertEqual(row["lends_to"], [])
                self.assertIsNone(row["git"])
                self.assertIsNone(row["tracked_files"])
                self.assertEqual(row["checks"], dict(git="inapplicable", tracked_files="inapplicable"))

    def test_unreadable(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp).resolve()
            shut = root / "shut"
            shut.mkdir()
            hidden = shut / "hidden"
            hidden.write_text("keep")
            shut.chmod(0)
            try:
                before = shut.stat()
                report = self.scan(root)
                self.assertEqual(report["coverage"]["walk"], "partial")
                self.assertEqual(report["coverage"]["borrowers"], "partial")
                self.assertEqual(report["unread"], [str(shut)])
                self.assertIn(dict(check="walk", code="unread", path=str(shut)), report["issues"])
                self.assertEqual(report["gaps"]["unreadable"], 1)
                self.assertIsNone(report["targets"][0]["lends_to"])
                self.assertEqual(shut.stat().st_ctime_ns, before.st_ctime_ns)
            finally:
                shut.chmod(0o700)
            self.assertEqual(hidden.read_text(), "keep")

    def test_help(self):
        for flag in ("-h", "--help"):
            result = self.invoke(flag)
            self.assertEqual(result.stdout, "")
            for term in ("--schema", "--candidate PATH", "selection", "outside_worktrees", "coverage", "partial", "read-only", "noninteractive"):
                self.assertIn(term, result.stderr)

    def test_invalid(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp).resolve()
            folder = root / "valid"
            folder.mkdir()
            plain = root / "file"
            plain.write_text("untouched")
            for args, reason in [
                ([], "usage"), (["--bogus"], "usage"), (["--schema", root], "usage"),
                ([folder, root / "missing"], "cannot find"),
                ([folder, plain], "folder"), ([folder, folder], "overlap"),
                ([root, folder], "overlap"), ([folder, root], "overlap"),
            ]:
                with self.subTest(args=args):
                    result = self.invoke(*args, code=2)
                    self.assertEqual(result.stdout, "")
                    self.assertIn(reason, result.stderr)
            self.assertEqual(plain.read_text(), "untouched")

    def test_candidate_requires_explicit_scope(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp).resolve() / "scan"
            outside = root.with_name("scan-other")
            root.mkdir()
            outside.mkdir()
            (root / "escape").symlink_to(outside)
            plain = root / "file"
            plain.write_text("keep")
            for args, reason in [
                (["--candidate", root], "usage"), ([root, "--candidate"], "usage"),
                ([root, "--candidate", plain], "folder"),
                ([root, "--candidate", root / "missing"], "cannot find"),
                ([root, "--candidate", root, "--candidate", outside], "outside"),
                (["--candidate", root / "escape", root], "outside"),
            ]:
                with self.subTest(args=args):
                    result = self.invoke(*args, code=2)
                    self.assertEqual(result.stdout, "")
                    self.assertIn(reason, result.stderr)

    def test_candidate_shared_links_and_nested_paths(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp).resolve()
            parent, right = root / "ordinary", root / "other"
            left = parent / "nested"
            left.mkdir(parents=True)
            right.mkdir()
            size = 1 << 20
            (left / "a").write_bytes(os.urandom(size))
            os.link(left / "a", right / "b")
            (root / "retained").write_bytes(os.urandom(size))
            alias = root / "alias"
            alias.symlink_to(parent)
            before = snapshot(root)
            full = self.scan(root)
            one = self.output(root, "--candidate", left)
            self.assertEqual(one["selection"]["together"], dict(at_least=0, at_most=0))
            pair = self.output("--candidate", left, root, "--candidate", right,
                               "--candidate", alias, "--candidate", parent)
            chosen = pair["selection"]
            self.assertEqual(chosen["paths"], [str(parent), str(right)])
            self.assertEqual(chosen["files"], 2)
            self.assertEqual(chosen["apparent_bytes"], size)
            self.assertEqual(chosen["together"], dict(at_least=size, at_most=size))
            self.assertEqual(chosen["lends_to"], [])
            self.assertTrue(all(g["check"] == "inapplicable" for g in chosen["git"]))
            for key in ("roots", "together", "apparent_bytes", "gaps", "unread"):
                self.assertEqual(pair[key], full[key])
            self.assertGreater(pair["apparent_bytes"], size)
            self.assertEqual([row["path"] for row in pair["targets"]], [str(root)])
            self.assertEqual(snapshot(root), before)

    def test_candidate_clones_across_roots(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp).resolve()
            left, right = root / "left", root / "right"
            left.mkdir()
            right.mkdir()
            size = 2 << 20
            (left / "source").write_bytes(os.urandom(size))
            subprocess.run(["/bin/cp", "-c", left / "source", right / "clone"], check=True)
            before = snapshot(root)
            one = self.output(left, right, "--candidate", left)
            self.assertEqual(one["selection"]["together"], dict(at_least=0, at_most=0))
            pair = self.output(left, "--candidate", right, right, "--candidate", left)
            self.assertEqual(pair["selection"]["apparent_bytes"], 2 * size)
            self.assertEqual(pair["selection"]["together"], dict(at_least=0, at_most=size))
            self.assertEqual(pair["selection"]["together"], pair["together"])
            self.assertTrue(all(row["frees_bytes"]["at_most"] == 0 for row in pair["targets"]))
            self.assertEqual(snapshot(root), before)

    def test_candidate_surviving_borrowers(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp).resolve()
            lender, middle, retained = [root / name for name in ("lender", "middle", "third")]
            lender.mkdir()
            git(lender, "init", "-q")
            git(lender, "commit", "--allow-empty", "-qm", "fixture")
            git(root, "clone", "-q", "--shared", lender, middle)
            git(root, "clone", "-q", "--shared", middle, retained)
            before = snapshot(root)
            one = self.output(root, "--candidate", lender)
            self.assertEqual(one["selection"]["lends_to"], [str(middle), str(retained)])
            both = self.output(root, "--candidate", lender, "--candidate", middle)
            self.assertEqual(both["selection"]["lends_to"], [str(retained)])
            rows = {row["path"]: row for row in both["targets"]}
            self.assertEqual(rows[str(lender)]["lends_to"], [str(middle), str(retained)])
            self.assertEqual(snapshot(root), before)
            shut = root / "shut"
            shut.mkdir()
            shut.chmod(0)
            try:
                partial = self.output(root, "--candidate", lender, "--candidate", middle)
                self.assertEqual(partial["selection"]["lends_to"], [str(retained)])
                self.assertEqual(partial["coverage"]["borrowers"], "partial")
                self.assertEqual(partial["gaps"]["unreadable"], 1)
                self.assertEqual(partial["selection"]["gaps"]["unreadable"], 0)
                self.assertEqual(partial["unread"], [str(shut)])
                hidden = self.output(root, "--candidate", shut)
                self.assertIsNone(hidden["selection"]["lends_to"])
                self.assertIsNone(hidden["selection"]["outside_worktrees"])
                self.assertEqual(hidden["selection"]["gaps"]["unreadable"], 1)
                outside_gap = self.output(root, "--candidate", retained)
                self.assertIsNone(outside_gap["selection"]["lends_to"])
            finally:
                shut.chmod(0o700)

    def test_candidate_git_and_worktrees(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp).resolve()
            repo, outside = root / "scan", root / "outside tree"
            chosen, sibling = repo / "art[1]", repo / "art1"
            chosen.mkdir(parents=True)
            sibling.mkdir()
            (repo / ".gitignore").write_text("*.cache\n")
            for folder in (chosen, sibling):
                (folder / "tracked").write_text("keep")

            (sibling / "another").write_text("keep")
            git(repo, "init", "-q")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "fixture")
            git(repo, "worktree", "add", "-q", "--detach", outside)
            (chosen / "new\nfile").write_text("keep")
            (chosen / "local.cache").write_text("keep")
            for name in ("first", "second", "extra.cache", "more.cache"):
                (sibling / name).write_text("outside selection")
            (outside / "extra").write_text("outside scan")
            before = snapshot(root)
            report = self.output(repo, "--candidate", chosen)
            self.assertEqual(report["roots"], [str(repo)])
            self.assertEqual([row["path"] for row in report["targets"]], [str(repo)])
            selection = report["selection"]
            self.assertEqual(selection["git"], [dict(path=str(chosen), checkout=str(repo), check="ok",
                                                     files=dict(tracked=1, untracked=1, ignored=1))])
            self.assertEqual(selection["outside_worktrees"], [str(outside)])
            self.assertEqual(selection["lends_to"], [])
            widened = self.output(repo, outside, "--candidate", repo)
            self.assertEqual(widened["selection"]["outside_worktrees"], [])
            self.assertEqual(widened["selection"]["lends_to"], [str(outside)])
            self.assertEqual(widened["selection"]["git"][0]["files"], dict(tracked=4, untracked=3, ignored=3))
            self.assertEqual(snapshot(root), before)

    def test_candidate_failed_git(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp).resolve()
            (root / ".git").mkdir()
            report = self.output(root, "--candidate", root)
            self.assertEqual(report["selection"]["git"], [dict(path=str(root), checkout=str(root),
                                                               check="failed", files=None)])
            self.assertIsNone(report["selection"]["outside_worktrees"])
            for check in ("candidate_git", "worktrees"):
                self.assertIn(dict(check=check, code="check_failed", path=str(root)), report["issues"])
            self.assertEqual(report["coverage"]["checks"], "partial")

    def test_output_error(self):
        with open("/dev/null", "rb") as read_only:
            result = self.invoke("--schema", code=1, stdout=read_only)
            self.assertIn("stdout", result.stderr)

    def test_git_and_tracked_files(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp).resolve()
            good, broken = root / "healthy", root / "broken"
            for folder in (good, broken):
                (folder / ".build").mkdir(parents=True)
                (folder / "Package.swift").write_text("keep")
            (broken / ".git").mkdir()
            git(good, "init", "-q")
            git(good, "add", "Package.swift")
            git(good, "commit", "-qm", "fixture")

            before = snapshot(root)
            report = self.scan(root)
            self.assertEqual(snapshot(root), before)
            rows = {Path(row["path"]): row for row in report["targets"]}
            self.assertEqual(rows[good]["checks"]["git"], "ok")
            self.assertIsNone(rows[good]["git"]["unfinished"])
            self.assertEqual(rows[good / ".build"]["checks"]["tracked_files"], "ok")
            self.assertEqual(rows[good / ".build"]["tracked_files"], 0)
            self.assertEqual(report["coverage"]["checks"], "partial")
            for path, check in ((broken, "git"), (broken / ".build", "tracked_files")):
                self.assertEqual(rows[path]["checks"][check], "failed")
                self.assertIsNone(rows[path][check])
                self.assertIn(dict(check=check, code="check_failed", path=str(path)), report["issues"])

    def test_unread_alternates(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp).resolve()
            alternates = root / "objects/info/alternates"
            alternates.parent.mkdir(parents=True)
            alternates.write_text('"unclosed')
            report = self.scan(root)
            self.assertEqual(report["coverage"]["walk"], "complete")
            self.assertEqual(report["coverage"]["borrowers"], "partial")
            self.assertIn(dict(check="lends_to", code="unread", path=str(alternates)), report["issues"])
            self.assertIsNone(report["targets"][0]["lends_to"])

    def test_schema(self):
        schema = self.output("--schema")
        self.assertEqual(schema["properties"]["version"]["const"], 1)
        self.assertIn("targets", schema["required"])
        self.assertIn("issues", schema["required"])
        self.assertIn("coverage", schema["required"])
        self.assertIn("selection", schema["required"])
        self.assertIn("outside_worktrees", schema["$defs"]["selection"]["required"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
