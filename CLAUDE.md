# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this repository is

A template for maintaining a fork of another project. The product is one script, `tooling/workbench.py`, together with a scheduled GitHub workflow and the documentation in `docs/fork/`. `workbench.py init`, run inside a clone of a fork, copies those three into it (the `SHIPPED` constant). The rest of this repository, including this file, never reaches a fork.

The branch model in `docs/fork/guide.md` (`upstream-mirror`, `integration`, `develop`, one branch per patch) applies to a fork that uses the template. This repository has only `main` and ordinary topic branches, no `upstream` remote and no `workbench.toml`.

## Commands

```bash
python3 tooling/test_workbench.py                      # all tests, one to two minutes
python3 tooling/test_workbench.py SyncTest             # one class
python3 tooling/test_workbench.py SyncTest.test_abort  # one test
uv run --no-project --python 3.11 python tooling/test_workbench.py   # oldest supported Python
uvx --from actionlint-py actionlint                    # after editing a workflow
python3 tooling/fuzz_workbench.py 300                  # after editing the class Repairs, see below
```

A push is not tested on macOS by GitHub (see `test.yml`), so run all tests on a Mac before it. `python3` MUST be 3.11 or newer on its `PATH`, as `WorkflowTest` calls it by that name.

There is no build step and no dependency. The script itself cannot run in this checkout, because it needs a fork; use the tests.

## Architecture of `workbench.py`

- `parse_config` turns `workbench.toml` into frozen dataclasses. Defaults live in the dataclasses, and an unknown key is an error.
- `Git` runs git in one directory, with literal path arguments.
- `Workbench` holds one method per command. `run_gates` is the only place that runs gate commands.
- `Staged` is the primitive under `sync`, `build` and `release`: a branch `workbench/<operation>` and a worktree under the user cache directory, where a merge is prepared, checked, and only then promoted with `move_branch`. There is no state file. The branch existing means that an operation is in progress, and `resume` derives what was merged from the history.
- `Repairs` finds what careless work left behind, such as a merge in the wrong direction, and prints the commands that put it right. It runs after `status`, `sync`, `build` and `release`. Each check returns a `Problem`, and only the first one with steps is shown, because its steps change what the next check sees. It compares content in memory (`Git.carry`) and writes no branch, except for a local copy of one that only origin has.
- `merge_commit` puts protected paths back before it counts conflicts, so a conflict in a protected file never reaches the user.

Properties that a change must keep:

- A target branch moves only after every blocking gate passed on exactly the commit it moves to.
- The user's checkout is not switched to another commit, and uncommitted work is never overwritten (`switch --no-overwrite-ignore` moves the branch it is on; never `--hard` outside the tool's own worktrees).
- An operation that could not find out something fails. It does not report "nothing to do".
- In `sync-upstream.yml`, the job that runs gates has no write token, and the job with the token runs no upstream code.

## Tests

`ForkCase` in `test_workbench.py` creates an upstream, a fork and an origin as real repositories, and every test runs the script as a subprocess. When adding a check to the script, break it on purpose once and see its test fail.

`fuzz_workbench.py` does random careless work in small forks and then follows the printed steps literally, the way a careless agent does. It prints the seed of each fork that ends badly; `1 --seed N -v` shows what happened there. Turn each finding into a test in `RepairTest`. It is not part of a push or of CI.

`DocsTest` fails when a setting or command is missing from the documentation, a message of the script is missing from the runbook, a command would open an editor, or a link leads nowhere. Some recipes of the guide are run as they are written: `RemoveTest`, `HotfixTest`, `StrayTest`.

`WalkthroughTest` runs every command of `docs/fork/walkthrough.md` in order and compares the output that the page shows.

`WorkflowTest` runs the shell steps of `sync-upstream.yml` in local clones. It does not cover conditions, permissions, environments or the actions that the workflow uses.

## Documentation

`docs/fork/` is written for the people working in a fork and `README.md` for someone choosing a tool. State requirements with MUST and NEVER, give the exact command for each action, use checklists for sequences, and leave out introductions and praise. Commands in a block MUST be complete, so that a reader or an agent can run them as they are.

Each fact belongs in one file: the first time through in `walkthrough.md`, tasks and settings in `guide.md`, error messages in `runbook.md`, upstream etiquette in `filing-guide.md`. `docs/fork/README.md` is the page that an agent in a fork reads first: the command to run before the first edit, and the rules.
