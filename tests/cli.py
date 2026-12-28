"""Exercise the release binary with python3 tests/cli.py ./coroner."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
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
        self.assertIsNone(data["comparison"])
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

    def test_since_requires_evidence(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp).resolve() / "scan"
            root.mkdir()
            prior = root.with_name("previous.json")
            args = [root, "--candidate", root]
            old = self.output(*args)
            for path in (("issues",), ("targets", 0, "identity"), ("targets", 0, "in_use_by"),
                         ("activity", "missing_mtimes"), ("selection", "identities", 0, "identity"),
                         ("selection", "lends_to")):
                with self.subTest(missing=path):
                    data = json.loads(json.dumps(old))
                    parent = data
                    for key in path[:-1]:
                        parent = parent[key]
                    del parent[path[-1]]
                    prior.write_text(json.dumps(data))
                    self.assertEqual(self.invoke(*args, "--since", prior, code=2).stdout, "")
            row, = old["targets"]
            self.assertEqual(row["identity"], old["selection"]["identities"][0]["identity"])
            scope, = old["selection"]["git"]
            extra = dict(scope, path=str(root) + "/../outside")
            gap = dict(unreadable=1, elsewhere=0)
            changed = dict(row["identity"], inode=row["identity"]["inode"] + 1)
            for identity in (changed, None):
                with self.subTest(identity=identity):
                    selection = dict(old["selection"], identities=[dict(path=str(root), identity=identity)])
                    prior.write_text(json.dumps(dict(old, selection=selection)))
                    self.assertEqual(self.invoke(*args, "--since", prior, code=2).stdout, "")
            for data in (dict(old, coverage=dict(old["coverage"], walk="")),
                         dict(old, selection=dict(old["selection"], git=[scope, extra])),
                         dict(old, targets=[dict(row, gaps=gap)]),
                         dict(old, selection=dict(old["selection"], gaps=gap)),
                         dict(old, gaps=gap),
                         dict(old, issues=[dict(check="walk", code="unread", path=str(root))]),
                         dict(old, targets=[dict(row, checks=dict(git="ok", tracked_files="inapplicable"))])):
                with self.subTest(contradiction=data):
                    prior.write_text(json.dumps(data))
                    self.assertEqual(self.invoke(*args, "--since", prior, code=2).stdout, "")

    def test_candidate_inside_bare_repository(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            parent = Path(tmp).resolve()
            root, outside = parent / "scan", parent / "outside"
            repo, bare = parent / "repo", root / "bare.git"
            root.mkdir()
            repo.mkdir()
            git(repo, "init", "-q")
            git(repo, "commit", "--allow-empty", "-qm", "fixture")
            git(root, "clone", "-q", "--bare", repo, bare)
            git(bare, "worktree", "add", "-q", "--detach", outside)
            store = bare / "objects"
            for scan, path in ((root, bare), (root, store), (store, store), (store, store / "pack")):
                with self.subTest(scan=scan, path=path):
                    selected = self.output(scan, "--candidate", path)["selection"]
                    self.assertEqual(selected["outside_worktrees"], [str(outside)])
                    self.assertEqual(selected["git"], [dict(path=str(path), checkout=None, check="inapplicable", files=None)])

    def test_checkout_with_bare_layout_names(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp).resolve()
            git(root, "init", "-q")
            for name in ("objects", "refs", ".build"):
                (root / name).mkdir()
            for name in ("HEAD", "Package.swift", ".build/kept"):
                (root / name).touch()
            git(root, "add", "-f", ".build/kept")
            git(root, "commit", "-qm", "fixture")
            build = root / ".build"
            for args in ([], ["--candidate", build]):
                report = self.output(root, *args)
                row = next(r for r in report["targets"] if r["path"] == str(build))
                self.assertEqual(row["owner"]["path"], str(root))
                self.assertEqual(row["tracked_files"], 1)
                if args:
                    self.assertEqual(report["selection"]["git"][0]["files"]["tracked"], 1)

    def test_candidate_partial_object_store(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp).resolve()
            repo = root / "repo"
            repo.mkdir()
            git(repo, "init", "-q")
            git(repo, "commit", "--allow-empty", "-qm", "fixture")
            git(repo, "repack", "-ad")
            git(root, "clone", "-q", "--shared", repo, root / "borrower")
            pack = repo / ".git/objects/pack"
            self.assertTrue(list(pack.glob("*.pack")))
            report = self.output(root, "--candidate", pack)
            self.assertIsNone(report["selection"]["lends_to"])
            self.assertIn(dict(check="lends_to", code="partial_store", path=str(pack)), report["issues"])
            self.assertEqual(self.output(root, "--candidate", repo / ".git/refs")["selection"]["lends_to"], [])

    def test_candidate_unreadable_git_link(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp).resolve()
            repo, tree = root / "repo", root / "tree"
            repo.mkdir()
            git(repo, "init", "-q")
            git(repo, "commit", "--allow-empty", "-qm", "fixture")
            git(repo, "worktree", "add", "-q", "--detach", tree)
            child = tree / "cache"
            child.mkdir()
            marker = tree / ".git"
            mode = marker.stat().st_mode
            marker.chmod(0)
            try:
                for path in (tree, child):
                    with self.subTest(path=path):
                        report = self.output(root, "--candidate", path)
                        selected = report["selection"]
                        self.assertEqual(selected["git"], [dict(path=str(path), checkout=None, check="failed", files=None)])
                        self.assertIsNone(selected["outside_worktrees"])
                        self.assertIn(dict(check="candidate_git", code="check_failed", path=str(path)), report["issues"])
            finally:
                marker.chmod(mode)

    def test_scan_evidence(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp).resolve()
            chosen = root / "ordinary"
            chosen.mkdir()
            empty = self.output(root, "--candidate", chosen)
            self.assertIsNone(empty["selection"]["activity"]["newest_mtime_ms"])
            for parent, stamp in ((chosen, 1250), (root, 2500)):
                item = parent / "file"
                item.write_text("content")
                os.utime(item, ns=(0, stamp * 1_000_000))
            start = time.time_ns() // 1_000_000
            data = self.output(root, "--candidate", chosen)
            self.assertLessEqual(start, data["scan_ms"])
            self.assertLessEqual(data["scan_ms"], time.time_ns() // 1_000_000)
            row, = data["targets"]
            self.assertEqual(row["identity"], dict(device=root.stat().st_dev, inode=root.stat().st_ino))
            self.assertEqual(row["activity"], dict(newest_mtime_ms=2500, missing_mtimes=0))
            self.assertEqual(data["activity"], row["activity"])
            self.assertEqual(data["selection"]["activity"], dict(newest_mtime_ms=1250, missing_mtimes=0))
            self.assertEqual(data["selection"]["identities"], [
                dict(path=str(chosen), identity=dict(device=chosen.stat().st_dev, inode=chosen.stat().st_ino))])

    def test_since_same_scope(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            a, b, prior = [Path(tmp).resolve() / n for n in ("a", "b", "previous.json")]
            a.mkdir()
            b.mkdir()
            alias = a.with_name("alias")
            alias.symlink_to(a)
            (a / "child").mkdir()
            data = self.output(a, b, "--candidate", a, "--candidate", b)
            data["scan_ms"] = 123
            data["targets"].reverse()
            for key in ("git", "paths", "identities"):
                data["selection"][key].reverse()
            data["extra"] = "future v1"
            prior.write_text(json.dumps(data))
            before = snapshot(prior.parent)
            again = self.output("--since", prior, b, alias, "--candidate", b,
                                "--candidate", a / "child", "--candidate", alias)
            self.assertEqual(again["roots"], [str(b), str(a)])
            self.assertEqual(again["selection"]["identities"],
                             [dict(path=r["path"], identity=r["identity"]) for r in again["targets"]])
            self.assertEqual(again["comparison"], dict(previous_scan_ms=123, unavailable=[],
                                                       scan={}, selection={}, replaced_candidates=[], targets=[]))
            self.assertEqual(snapshot(prior.parent), before)

    def test_since_changes(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp).resolve() / "root"
            prior = root.with_name("previous.json")
            build = root / ".build"
            candidate = build / "cache"
            candidate.mkdir(parents=True)
            (root / "Package.swift").touch()
            args = [root, "--candidate", candidate]
            old = self.output(*args)
            prior.write_text(json.dumps(old))
            (candidate / "file").write_bytes(os.urandom(1 << 20))
            new = self.output(*args, "--since", prior)
            diff = new["comparison"]
            self.assertEqual(diff["scan"]["together"], dict(at_least=0, at_most=0))
            self.assertEqual(new["together"], dict(at_least=1 << 20, at_most=1 << 20))
            self.assertEqual(diff["selection"]["apparent_bytes"], 0)
            self.assertIsNone(diff["selection"]["activity"]["newest_mtime_ms"])
            self.assertEqual([r["path"] for r in diff["targets"]], [str(root), str(build)])
            for row in diff["targets"]:
                self.assertEqual(row["status"], "changed")
                self.assertEqual(row["before"]["files"], 1 if row["path"] == str(root) else 0)
                self.assertEqual(row["before"]["frees_bytes"]["at_most"], 0)
            prior.write_text(json.dumps(new))
            build.rename(root.with_name("saved"))
            candidate.mkdir(parents=True)
            again = self.output("--since", prior, *args)["comparison"]
            self.assertEqual(again["replaced_candidates"], [str(candidate)])
            self.assertEqual(again["targets"][1]["status"], "replaced")
            self.assertIn("identity", again["targets"][1]["before"])

    def test_since_observation_gaps(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp).resolve() / "root"
            prior = root.with_name("previous.json")
            project = root / "project"
            build = project / ".build"
            build.mkdir(parents=True)
            (project / "Package.swift").touch()
            (build / "hidden").write_text("keep")
            old = self.output(root)
            prior.write_text(json.dumps(old))

            def status(report):
                rows = {r["path"]: r["status"] for r in report["comparison"]["targets"]}
                return rows[str(build)]

            project.chmod(0)
            try:
                partial = self.output(root, "--since", prior)
                self.assertEqual(status(partial), "unobserved")
                self.assertIn("gaps", partial["comparison"]["scan"])
                self.assertIn("issues", partial["comparison"]["scan"])
                self.assertIsNone(partial["activity"]["newest_mtime_ms"])
                self.assertEqual(partial["gaps"]["unreadable"], 1)
            finally:
                project.chmod(0o700)
            prior.write_text(json.dumps(partial))
            self.assertEqual(status(self.output(root, "--since", prior)), "previously_unobserved")
            prior.write_text(json.dumps(old))
            saved = root.with_name("saved")
            build.rename(saved)
            absent = self.output(root, "--since", prior)
            self.assertEqual(status(absent), "disappeared")
            saved.rename(build)
            prior.write_text(json.dumps(absent))
            self.assertEqual(status(self.output(root, "--since", prior)), "added")

    def test_since_older_v1(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp).resolve() / "scan"
            root.mkdir()
            prior = root.with_name("previous.json")
            old = self.output(root)
            for key in ("scan_ms", "activity", "comparison", "selection"):
                del old[key]
            row, = old["targets"]
            del row["activity"]
            identity = row.pop("identity")
            with_coverage = json.dumps(old)
            del old["coverage"], old["issues"]
            for field, value in (("checks", row.pop("checks")), ("identity", identity)):
                prior.write_text(json.dumps(dict(old, targets=[dict(row, **{field: value})])))
                self.assertEqual(self.invoke(root, "--since", prior, code=2).stdout, "")
            prior.write_text(json.dumps(old))
            diff = self.output(root, "--since", prior)["comparison"]
            self.assertIsNone(diff["previous_scan_ms"])
            self.assertCountEqual(diff["unavailable"], ["scan_ms", "identity", "activity", "coverage", "issues", "checks"])
            self.assertEqual(diff["targets"], [])
            self.assertNotIn("issues", diff["scan"])
            chosen = self.output(root, "--candidate", root)
            for key in ("scan_ms", "activity", "comparison"):
                del chosen[key]
            for key in ("activity", "identity"):
                del chosen["targets"][0][key]
            for key in ("activity", "identities"):
                del chosen["selection"][key]
            prior.write_text(json.dumps(chosen))
            diff = self.output(root, "--candidate", root, "--since", prior)["comparison"]
            self.assertCountEqual(diff["unavailable"], ["scan_ms", "identity", "activity"])
            self.assertEqual(diff["selection"], {})
            self.assertEqual(diff["replaced_candidates"], [])

            (root / "Package.swift").touch()
            build = root / ".build"
            build.mkdir()
            for text, status in ((json.dumps(old), "previously_unobserved"), (with_coverage, "added")):
                prior.write_text(text)
                changes = self.output(root, "--since", prior)["comparison"]["targets"]
                self.assertIn(dict(path=str(build), status=status, before={}), changes)

    def test_since_invalid(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp).resolve() / "root"
            other, prior = root.with_name("other"), root.with_name("previous.json")
            chosen = root / "cache"
            chosen.mkdir(parents=True)
            other.mkdir()
            old = self.output(root, "--candidate", chosen)
            prior.write_text(json.dumps(old))
            for args, reason in [
                ([root, "--since"], "usage"), (["--since", prior], "usage"),
                ([root, "--since", prior, "--since", prior], "usage"),
                ([root, "--since", root], "regular file"),
                ([root, "--since", root / "missing"], "cannot read"),
                ([other, "--since", prior], "roots"),
                ([root, "--since", prior], "candidates"),
                ([root, "--candidate", root, "--since", prior], "candidates"),
            ]:
                with self.subTest(args=args):
                    result = self.invoke(*args, code=2)
                    self.assertEqual(result.stdout, "")
                    self.assertIn(reason, result.stderr)
            row, = old["targets"]
            for text, reason in [
                ("{", "invalid"), ("null", "invalid"), ('{"version":1}', "invalid"),
                (json.dumps(old) + "{}", "invalid"), ('{"version":42}', "version 42"),
                (json.dumps(dict(old, targets=[])), "invalid"),
                (json.dumps(dict(old, targets=[row, row])), "invalid"),
                (json.dumps(dict(old, targets=[row, dict(row, path=str(other))])), "invalid"),
                (json.dumps(dict(old, together=dict(at_least=2, at_most=1))), "invalid"),
                (json.dumps(dict(old, selection=dict(old["selection"], identities=[]))), "invalid"),
                (json.dumps(dict(old, targets=[dict(row, files="oops")])), "invalid"),
            ]:
                with self.subTest(reason=reason, size=len(text)):
                    prior.write_text(text)
                    result = self.invoke(root, "--candidate", chosen, "--since", prior, code=2)
                    self.assertEqual(result.stdout, "")
                    self.assertIn(reason, result.stderr)
                    self.assertEqual(prior.read_text(), text)

    def test_since_dependencies_and_use(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp).resolve() / "scan"
            repo = root / "repo"
            repo.mkdir(parents=True)
            git(repo, "init", "-q")
            git(repo, "commit", "--allow-empty", "-qm", "fixture")
            prior = root.with_name("previous.json")
            args = [root, "--candidate", repo]
            old = self.output(*args)
            prior.write_text(json.dumps(old))
            borrowers = [root / name for name in ("first", "second")]
            for borrower in borrowers:
                git(root, "clone", "-q", "--shared", repo, borrower)
            with (repo / "open").open("w") as handle:
                handle.write("active")
                handle.flush()
                new = self.output(*args, "--since", prior)
                by_path = {row["path"]: row for row in new["targets"]}
                row = by_path[str(repo)]
                self.assertEqual(row["git"]["untracked"], 1)
                self.assertIn(os.getpid(), [user["pid"] for user in row["in_use_by"]])
                self.assertEqual(new["selection"]["lends_to"], list(map(str, borrowers)))
                diff = new["comparison"]
                before = {r["path"]: r["before"] for r in diff["targets"]}[str(repo)]
                self.assertEqual(before["git"]["untracked"], 0)
                self.assertEqual(before["lends_to"], [])
                self.assertEqual(before["in_use_by"], [])
                self.assertEqual(diff["selection"]["lends_to"], [])
                self.assertEqual(diff["selection"]["git"][0]["files"]["untracked"], 0)
                row["lends_to"].reverse()
                new["selection"]["lends_to"].reverse()
                prior.write_text(json.dumps(new))
                again = self.output("--since", prior, *args)
                self.assertEqual(again["comparison"]["targets"], [])
                self.assertEqual(again["comparison"]["selection"], {})

    def test_since_missing_evidence(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp).resolve() / "root"
            root.mkdir()
            prior = root.with_name("previous.json")
            old = self.output(root, "--candidate", root)
            old["targets"][0]["identity"] = None
            old["selection"]["identities"][0]["identity"] = None
            old["selection"]["lends_to"] = None
            old["coverage"]["borrowers"] = "partial"
            old["unread"] = [str(root.with_name("outside"))]
            old["issues"].append(dict(check="lends_to", code="unread", path=old["unread"][0]))
            prior.write_text(json.dumps(old))
            self.assertEqual(self.invoke(root, "--candidate", root, "--since", prior, code=2).stdout, "")
            old["targets"][0]["lends_to"] = None
            prior.write_text(json.dumps(old))
            current = self.output(root, "--candidate", root, "--since", prior)
            diff = current["comparison"]
            self.assertEqual(diff["replaced_candidates"], [])
            self.assertEqual(diff["targets"], [dict(path=str(root), status="changed", before=dict(identity=None, lends_to=None))])
            self.assertIsNone(diff["selection"]["lends_to"])
            self.assertEqual(current["selection"]["lends_to"], [])
            self.assertEqual(diff["scan"]["unread"], old["unread"])
            self.assertEqual(current["unread"], [])

            # Input order must not change even the old values printed for a changed set.
            users = [dict(pid=99, command="b"), dict(pid=1, command="a")]
            old["targets"][0]["in_use_by"] = users
            old["unread"].append(str(root.with_name("another")))
            old["issues"].append(dict(check="lends_to", code="unread", path=old["unread"][1]))
            prior.write_text(json.dumps(old))
            first = self.output(root, "--candidate", root, "--since", prior)["comparison"]
            users.reverse()
            old["issues"].reverse()
            prior.write_text(json.dumps(old))
            second = self.output(root, "--candidate", root, "--since", prior)["comparison"]
            self.assertEqual(first, second)
            self.assertEqual(first["targets"][0]["before"]["in_use_by"], users)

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
            for term in ("--schema", "--since", "scan_ms", "identity", "newest_mtime_ms", "--candidate PATH", "selection", "outside_worktrees", "coverage", "partial", "read-only", "noninteractive"):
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
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp).resolve() / "scan"
            root.mkdir()
            prior = root.with_name("previous.json")
            args = [root, "--candidate", root]
            prior.write_text(json.dumps(self.output(*args)))
            current = self.output(*args, "--since", prior)
            for field in ("selection", "comparison"):
                self.assertEqual(set(current[field]), set(schema["$defs"][field]["required"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
