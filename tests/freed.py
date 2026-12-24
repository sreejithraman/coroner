"""Deletes folders on a scratch APFS volume and compares what that freed with coroner's range.

usage: python3 tests/freed.py ./coroner
"""
import json, os, plistlib, shutil, subprocess, sys, tempfile, time

MB = 1 << 20
SLACK = 256 * 1024  # file system records, which coroner does not count

def run(*args):
    return subprocess.run(args, check=True, capture_output=True).stdout

def free(volume):
    subprocess.run(["sync"])
    last = None
    while True:
        now = plistlib.loads(run("diskutil", "info", "-plist", volume))["APFSContainerFree"]
        if now == last:
            return now
        last = now
        time.sleep(1)

def write(path, mb, at=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "r+b" if at is not None else "wb") as f:
        f.seek((at or 0) * MB)
        f.write(os.urandom(mb * MB))

def clone(a, b):
    os.makedirs(os.path.dirname(b), exist_ok=True)
    run("cp", "-c", a, b)

def build(v):
    write(f"{v}/plain/a", 9)
    write(f"{v}/clone-one/a", 10); clone(f"{v}/clone-one/a", f"{v}/clone-two/a")
    write(f"{v}/clone-pair/a", 11); clone(f"{v}/clone-pair/a", f"{v}/clone-pair/b")
    write(f"{v}/link-one/a", 12); os.makedirs(f"{v}/link-two"); os.link(f"{v}/link-one/a", f"{v}/link-two/a")
    write(f"{v}/changed-one/a", 13); clone(f"{v}/changed-one/a", f"{v}/changed-two/a"); write(f"{v}/changed-two/a", 3, at=2)
    write(f"{v}/changed-pair/a", 14); clone(f"{v}/changed-pair/a", f"{v}/changed-pair/b"); write(f"{v}/changed-pair/b", 4, at=2)
    with open(f"{v}/plain/sparse", "wb") as f:
        f.truncate(200 * MB)

tool = os.path.abspath(sys.argv[1])
work = tempfile.mkdtemp(prefix="coroner-freed-")
volume = f"{work}/v"
bad = 0
subprocess.run(["hdiutil", "create", "-size", "600m", "-fs", "APFS", "-volname", "coroner", "-type", "SPARSE", f"{work}/d"], check=True, capture_output=True)
subprocess.run(["hdiutil", "attach", "-nobrowse", "-mountpoint", volume, f"{work}/d.sparseimage"], check=True, capture_output=True)
try:
    build(volume)
    print(f"{'deleted':14} {'du':>7} {'at least':>9} {'at most':>8} {'freed':>7}  MB")
    for name in ["plain", "clone-one", "clone-two", "clone-pair", "link-one", "link-two", "changed-one", "changed-two", "changed-pair"]:
        before = free(volume)
        seen = json.loads(run(tool, f"{volume}/{name}"))
        shutil.rmtree(f"{volume}/{name}")
        freed = free(volume) - before
        lo, hi = seen["together"]["at_least"], seen["together"]["at_most"]
        ok = lo - SLACK <= freed <= hi + SLACK
        bad += not ok
        print(f"{name:14} {seen['apparent_bytes']/MB:7.1f} {lo/MB:9.1f} {hi/MB:8.1f} {freed/MB:7.1f}  {'ok' if ok else 'WRONG'}")
finally:
    subprocess.run(["hdiutil", "detach", "-force", volume], capture_output=True)
    shutil.rmtree(work)
sys.exit(bad > 0)
