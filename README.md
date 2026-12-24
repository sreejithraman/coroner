<p align="center"><img src="docs/hero.jpg" alt="A morgue at night. On the slab, under a sheet, lies an old hard drive with a toe tag that reads node_modules."></p>

<p align="center"><b>Finds out what killed your disk space.</b><br>It examines the bodies. It never buries them.</p>

`coroner` looks at the worktrees, checkouts and build folders on a Mac and reports what deleting each one would **really** free, who it belongs to, and who still depends on it. It is read-only, prints JSON, and is written in [Blood](https://github.com/anomalyco/blood).

```sh
coroner ~/Projects > report.json
jq -r '.targets[] | [.frees_bytes.at_least, .kind, .path] | @tsv' report.json | head
```

## `du` is an unreliable witness

<img align="right" width="380" src="docs/clones.jpg" alt="Two hard drives on one slab, fed by a single shared vessel.">

APFS lets copies share their blocks, and `du` counts every copy in full. Delete one of two clones and nothing comes back: the other is still using the blood supply.

So `coroner` gives a range. `at_least` is what only this folder holds. `at_most` adds blocks shared inside the folder, and blocks shared with a file macOS will not name.

One real set of worktrees looked like 92 GB. Deleting all of it would have freed about 41 GB.

<br clear="right">

<p align="center"><img width="800" src="docs/freed.svg" alt="Bar chart. An ordinary folder: du says 9 MB, 9 freed. One of two clones: 10, 0 freed. Both clones: 22, 11 freed. One of two hard links: 12, 0 freed. A changed clone: 13, 3 freed."></p>

## Some of the dead are still giving blood

<img align="right" width="380" src="docs/lender.jpg" alt="A dead drive on the slab, with transfusion lines running to three living drives in the shadows.">

A repository can read its Git objects out of another folder. Swift package builds do this to each other. Delete the lender and every borrower breaks.

`lends_to` names the folders that would go down with it, following the trail through repositories outside the scan.

<br clear="right">

## The report

| Field | What it tells you |
| --- | --- |
| `frees_bytes` | What deleting the folder would free, as `at_least` and `at_most` |
| `apparent_bytes` | What `du` would have told you |
| `owner` | The repository, checkout or Xcode project, and the evidence for it |
| `git` | Changed, untracked, ignored, unchecked and unpushed counts, and any unfinished merge or rebase |
| `tracked_files` | Files Git tracks inside a build folder, which no build brings back |
| `lends_to` | Folders that break if this one goes |
| `in_use_by` | Your processes with files open there |
| `gaps`, `unread` | What it could not read |

**`null` means unknown, never "none".** If something unreadable could be hiding a borrower, `coroner` says so.

**It never says "safe".** A finished folder and a paused one look the same on the slab. That call is yours.

## Install

You need an Apple silicon Mac with macOS 15 or later, Xcode Command Line Tools and Blood 0.0.22.

```sh
git clone https://github.com/sreejithraman/coroner && cd coroner
blood build coroner.main --release -o coroner
install -m 755 coroner ~/.local/bin/
```

Scan the folders you might delete **together with** every folder that could borrow from them. It cannot see borrowers outside the scan, and will not warn you about them.

## Hands off the evidence

Git runs inside a macOS sandbox that denies every write and all network access, so not even a repository's own filters can change anything. Nothing is fetched and no hook runs.

`blood test` runs the tests. `python3 tests/freed.py ./coroner` deletes folders on a scratch disk image and compares what came back with the prediction.

## Next of kin

The macOS folder scanner follows the approach in [Leech](https://github.com/cyriltovena/leech), a disk explorer also written in Blood ([MIT notice](licenses/leech.txt)). Released under the [MIT license](LICENSE).
