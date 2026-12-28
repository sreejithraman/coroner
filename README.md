<p align="center"><img src="docs/hero.jpg" alt="A morgue at night. On the slab, under a sheet, lies an old hard drive with a toe tag that reads node_modules."></p>

<p align="center"><b>Finds out what killed your disk space.</b><br>It examines the bodies. It never buries them.</p>

`coroner` gives cleanup agents versioned JSON evidence about disk use, ownership and dependencies on a Mac. It runs locally, read-only and noninteractively. The caller (for example, SreeStack's cleanup skill) owns ranking, approval and removal. Coroner never recommends deletion. It's written in [Blood](https://github.com/anomalyco/blood).

## Agent quickstart

Scan non-overlapping folders together, including every project that might borrow Git objects. Save the report outside those folders. Check the version and coverage before ranking by the lower bound, with paths breaking ties.

```sh
coroner --schema > schema.json &&
coroner ~/Projects > report.json &&
jq -e 'select(.version == 1 and .coverage != null) | {coverage, issues}' report.json &&
jq -r '.targets | sort_by(-.frees_bytes.at_least, .path) | .[:10][]
       | [.frees_bytes.at_least, .kind, .path] | @tsv' report.json
```

**Exit 0 can include partial evidence.** Resolve relevant gaps independently or keep the folder. Even a complete scan cannot see borrowers outside the roots or tell whether a task has finished. Recheck before acting.

## Evaluate a set of folders

Keep potential borrowers in the scan. Repeat `--candidate PATH` to ask about any folders at or below the explicit roots, including folders without target rows.

```sh
coroner ~/Projects --candidate ~/Projects/app/.build --candidate ~/Projects/cache > query.json &&
jq '{roots, coverage, issues, unread, selection}' query.json
```

Paths resolve from the working directory. A missing directory, file or symlink resolving outside the roots rejects the entire query with exit 2. `selection.paths` lists resolved paths in ascending order. Aliases collapse and a parent covers its children. With no candidates, `selection` is null.

- `selection.together` recomputes the range across the union. Two names for one hard-linked file can each free zero alone and release its blocks once together. `files`, `apparent_bytes` and `gaps` inside `selection` also describe the union. Top-level totals, targets and gaps still cover all roots.
- `selection.lends_to` identifies surviving repositories within the scan that read objects from the selection, including through other repositories. It excludes selected borrowers. Check the whole scan’s `coverage.borrowers` even when the selection has no gaps. Known paths survive partial coverage. With none found, partial coverage gives null and complete coverage gives `[]`. Also check for `partial_store` issues. A selection inside a borrowed object store (such as its pack directory) can affect borrowers even when whole-store discovery is complete. Git cannot identify dependencies on individual packs here, so the selection retains known borrowers or reports null.
- `selection.git[]` gives each selected path and nested repository its own check. For a checkout, `files` counts tracked index entries, untracked files and ignored files under that path. Git treats names literally. Counts from different repositories can overlap. `files` is null when the check failed or no checkout applies. See `check` and `candidate_git` issues.
- `selection.outside_worktrees` lists paths Git registers beyond the scan for the relevant repositories. These are leads only. Coroner never adds them to the walk. Registrations can be stale. Check `worktrees` issues and selection gaps for missing evidence. If either prevents a full result and no leads were found, the list is null.

## Recheck the same scope

Save reports outside the scan. Repeat the roots and candidates explicitly.

```sh
coroner --candidate ~/Projects/cache ~/Projects > previous.json &&
coroner --candidate ~/Projects/cache ~/Projects --since previous.json > current.json &&
jq '{scan_ms, coverage, comparison}' current.json
```

`--since` reads one regular file. Coroner stores no history and never follows paths from that file. Order and aliases can change. The resolved root set and collapsed candidate set must match. A missing requested folder, different scope, unreadable or malformed report, or unsupported version gives stderr and exit 2. A report with a comparison can be the next input. Previous comparisons and scan time never count as changes.

- `scan_ms` is the start time in Unix milliseconds. `activity.newest_mtime_ms` is the latest observed modification time of non-directory entries, in the same units, for all roots, a target or the candidate union. Null means no time was observed. Check `activity.missing_mtimes` for observed entries without times and `gaps` for skipped entries. Times can be preserved, reset or in the future. They cannot establish last use.
- Target `identity` and `selection.identities[]` give directory device and inode, including arbitrary candidates. Null identity means unavailable. Preserve integer precision. A changed pair at one path gives `replaced` or a path in `replaced_candidates`. Devices can be remounted and IDs reused. A scan is not atomic.
- `comparison` is null without `--since`. Otherwise `scan`, `selection` and each target’s `before` hold **old values of changed fields only**. Look up current values in the new report. An absent key means no observed difference for that field. A present null is the actual prior null. Compare the two `together` ranges directly for each scope. Never sum target changes.
- `comparison.targets` lists differences in path order. Matched rows are `changed` or `replaced`. A one-sided row is `added` or `disappeared` only when the walk missing it was complete. Otherwise it is `previously_unobserved` or `unobserved`, respectively. A target can lose its classification while the directory remains. A disappearance never proves deletion.
- `previous_scan_ms` is null for undated v1 input. `unavailable` lists older v1 evidence excluded from comparison. Without prior walk coverage, new rows are `previously_unobserved`. Empty differences mean only that the comparable observations agree. Check both scans for gaps, failed probes and unknown identities.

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

## Reading a v1 report

`coroner FOLDER...` and `coroner --schema` each write one JSON object to stdout and exit 0. The latter returns this binary's JSON Schema (draft 2020-12) without scanning. `-h` and `--help` print help to stderr and exit 0. Invalid usage, missing paths, files and overlapping roots produce only stderr and exit 2. A stdout write error exits 1. Discard output on failure.

Check `version` before parsing. In v1, ignore additional fields and treat unfamiliar diagnostics conservatively. Older v1 reports can lack `selection`, `coverage`, `issues`, target `checks`, `scan_ms`, `activity`, directory identities and `comparison`. Treat missing diagnostics as unknown. Removing fields or changing their types or meaning requires a new version.

Each part of `coverage` is `complete` or `partial` within its scope.

| Part | What can make it partial |
| --- | --- |
| `walk` | A folder, entry or metadata path could not be read, or a mount or cloud item was skipped. Sizes cover observed entries only. Missing sharing IDs can count a hard link more than once in apparent bytes and exclude possible savings from the range. |
| `borrowers` | A path in `unread` could hide a borrower, including an unreadable Git alternates file beyond the roots. Known borrowers still appear. |
| `checks` | An applicable Git, tracked-file, candidate Git, worktree registration, process, owner existence or local snapshot check could not answer. |

Each `issues[]` entry names a `check`, a stable `code` and a `path`. `unread` identifies a path the walk or dependency search could not inspect. `elsewhere` names the root containing skipped entries. `check_failed` identifies an unavailable result, including tool errors, timeouts and warnings. `ambiguous_path` means process output could not rule out a match. `partial_store` marks a selection inside a borrowed Git object store whose individual dependencies are unknown. A null issue path applies to the whole scan.

`roots` preserves argument order after resolving symlinks. `targets` lists roots, checkouts, worktrees and build folders by descending `frees_bytes.at_most`, then ascending path. A parent includes its children. Never sum the rows. Use `together` for all roots combined. All sizes are bytes. Local snapshots can delay actual recovery.

| Target field | How to interpret it |
| --- | --- |
| `frees_bytes`, `apparent_bytes` | Lower and upper reclaim estimates, and allocated space counting clones in full |
| `inside`, `files`, `gaps` | Enclosing target (null at the top), observed file count, and counts of unreadable and skipped entries |
| `owner` | Best available path and evidence. Null `exists` means unconfirmed or unidentified. Null `branch` means no branch established, including a detached HEAD. |
| `checks.git`, `checks.tracked_files` | `ok` accompanies a value. `failed` and `inapplicable` both accompany null. |
| `git` | Checkouts and worktrees only. Includes changed, untracked, ignored and unchecked counts. Unpushed commits are relative to local remote-tracking refs. Null `unfinished` in a Git result means no operation detected. |
| `tracked_files` | Generated folders with a known enclosing checkout only. Zero still leaves room for unique untracked work. |
| `nested_git` | Observed nested repositories. Null when unreadable entries may hide the first one. |
| `lends_to` | Borrowers and linked worktrees. With none observed, `[]` means complete borrower coverage in scope and null means incomplete coverage. |
| `in_use_by` | Current user's observed processes. Null means unknown. An empty list cannot rule out paused work. |

## Install

You need an Apple silicon Mac with macOS 15 or later, Xcode Command Line Tools and Blood 0.0.22.

```sh
git clone https://github.com/sreejithraman/coroner && cd coroner
blood build coroner.main --release -o coroner
install -m 755 coroner ~/.local/bin/
```

## Hands off the evidence

Git runs inside a macOS sandbox that denies every write and all network access, so not even a repository's own filters can change anything. Nothing is fetched and no hook runs.

`blood test` runs the Blood suite. Run `python3 tests/cli.py ./coroner` as a regular user to check the release binary against disposable fixtures. `python3 tests/volumes.py ./coroner` checks identities across two scratch APFS volumes. `python3 tests/freed.py ./coroner` deletes folders on a scratch disk image and compares what came back with the prediction.

## Next of kin

The macOS folder scanner follows the approach in [Leech](https://github.com/cyriltovena/leech), a disk explorer also written in Blood ([MIT notice](licenses/leech.txt)). Released under the [MIT license](LICENSE).
