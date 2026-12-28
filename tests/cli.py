"""Exercise the release binary with python3 tests/cli.py ./coroner."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


BINARY = Path(sys.argv.pop(1)).resolve()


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
            for term in ("--schema", "coverage", "partial", "read-only", "noninteractive"):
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
            git = ["/usr/bin/git", "-c", "user.name=fixture", "-c", "user.email=t@example.org",
                   "-c", "commit.gpgSign=false", "-c", "core.hooksPath=/dev/null"]
            for args in (["init", "-q"], ["add", "Package.swift"], ["commit", "-qm", "fixture"]):
                subprocess.run(git + args, cwd=good, check=True, timeout=20,
                               env={"HOME": tmp, "PATH": "/usr/bin:/bin"})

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
