"""Run python3 tests/volumes.py ./coroner on macOS to check multi-root APFS accounting."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from contextlib import contextmanager

SIZE = 2 << 20


@contextmanager
def volume():
    work = Path(tempfile.mkdtemp(prefix="coroner-vol-"))
    image = work / "disk.sparseimage"
    root = work / "mount"
    try:
        subprocess.run(["hdiutil", "create", "-type", "SPARSE", "-size", "256m",
                        "-fs", "APFS", "-volname", "coroner", image], check=True)
        subprocess.run(["hdiutil", "attach", "-nobrowse", "-mountpoint", root, image], check=True)
        yield root
    finally:
        if root.is_mount():
            subprocess.run(["hdiutil", "detach", root], check=True)
        if root.exists():
            root.rmdir()
        image.unlink(missing_ok=True)
        work.rmdir()


def matching_files(a, b, kind):
    # Background filesystem activity can offset the inode sequences on fresh volumes.
    candidates = [{}, {}]
    for i in range(128):
        for index, root in enumerate((a, b)):
            path = root / f"{kind}-{i}.tmp"
            path.touch()
            ino = path.stat().st_ino
            candidates[index][ino] = path
            if ino in candidates[1 - index]:
                return [files[ino] for files in candidates]
    raise RuntimeError("could not create matching inode numbers")


def check(tool, roots, apparent, low, high):
    report = json.loads(subprocess.check_output([tool, *roots]))
    print(json.dumps({k: report[k] for k in ("roots", "apparent_bytes", "together", "gaps")}))
    assert report["gaps"] == {"unreadable": 0, "elsewhere": 0}
    assert report["apparent_bytes"] == apparent * SIZE
    assert report["together"] == {"at_least": low * SIZE, "at_most": high * SIZE}
    assert len(report["targets"]) == len(roots)
    for row in report["targets"]:
        assert row["apparent_bytes"] == SIZE and row["frees_bytes"]["at_most"] == 0


def run(tool, a, b):
    assert a.stat().st_dev != b.stat().st_dev
    mount = str(a.resolve())
    report = json.loads(subprocess.check_output([tool, a.parent, "--candidate", a]))
    assert report["selection"]["gaps"] == {"unreadable": 0, "elsewhere": 1}
    assert report["unread"].count(mount) == 1
    assert report["issues"].count(dict(check="walk", code="unread", path=mount)) == 1
    print("Skipped candidate mount counted once", mount)
    for kind in ("link", "clone"):
        left, right = [], []
        for volume_root, source in zip((a, b), matching_files(a, b, kind)):
            x, y = volume_root / (kind + "-1"), volume_root / (kind + "-2")
            x.mkdir()
            y.mkdir()
            data = source.rename(x / "data")
            data.write_bytes(os.urandom(SIZE))
            if kind == "link":
                os.link(data, y / "data")
            else:
                subprocess.run(["cp", "-c", data, y / "data"], check=True)
            left.append(x)
            right.append(y)
        first, second = [(root / "data").stat() for root in (left[0], right[1])]
        print(kind, [(s.st_dev, s.st_ino, s.st_nlink) for s in (first, second)])
        assert (first.st_ino == second.st_ino) == (kind == "link")
        check(tool, [left[0], right[1]], 2, 0, 0)
        if kind == "link":
            check(tool, [left[0], right[0]], 1, 1, 1)
            check(tool, left + right, 2, 2, 2)
        else:
            check(tool, [left[0], right[0]], 2, 0, 1)
            check(tool, left + right, 4, 0, 2)


if __name__ == "__main__":
    with volume() as first, volume() as second:
        run(sys.argv[1], first, second)
