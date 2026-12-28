Keep Coroner local, read-only and noninteractive. Agents consume versioned JSON evidence.
Leave cleanup policy, approval and deletion to the caller, including SreeStack.
Preserve v1 calls and field meanings. Keep `--schema`, help and CLI tests in sync.
Distinguish missing evidence from a successful empty result.

This is a Blood package (`package.blood` + `.blood` files).
Run `blood guide` for syntax/laws, `blood guide std` for typed stdlib signatures, and `blood guide list` for all topics.
Run `blood check` and `blood test` after edits (both auto-sync disk).
For CLI changes, build on macOS with `blood build coroner.main --release -o coroner`
and run `python3 tests/cli.py ./coroner` as a regular user.
