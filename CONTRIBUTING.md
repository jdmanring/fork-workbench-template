# Contributing to Fork Workbench

This file is about the workbench itself. For work in a fork that uses it, see [docs/fork/guide.md](docs/fork/guide.md).

The [code of conduct](CODE_OF_CONDUCT.md) applies to every contribution and discussion.

## Rules

- `tooling/workbench.py` MUST run with the standard library of Python 3.11 alone.
- A target branch MUST move only after every blocking gate passed on exactly the commit it moves to.
- A command MUST NOT change the user's checkout, except to move a branch that is checked out and has no conflicting changes. It NEVER overwrites uncommitted work, and uses `--hard` only in worktrees of its own.
- An operation that could not find something out MUST fail. It NEVER reports that there is nothing to do.
- In `sync-upstream.yml`, the job that runs gates MUST NOT have a write token, and the job with the token MUST NOT run upstream's code.
- A failure MUST end in a non-zero exit status and a message that names the next step.
- Every change in behavior MUST come with a test that fails without it.
- The commands and the output in `docs/fork/walkthrough.md` are run by `WalkthroughTest`. A comment in a block, such as `# edit widget.py`, stands for what the reader does, and the test has to know it.
- `init` copies `docs/fork/`, the script and `sync-upstream.yml` into forks. Nothing else in this repository reaches them.

## How the script is built

| Part of `tooling/workbench.py` | What it does |
|---|---|
| `parse_config` | Reads `workbench.toml` into dataclasses, which hold the defaults. An unknown key is an error |
| `Git` | Runs Git in one directory. Paths are literal, not patterns |
| `Workbench` | Has one method for each command. Every gate runs through `run_gates_in`, which also checks that the gate changed no tracked file and made no commit |
| `Staged` | Prepares a merge for `sync`, `build` and `release` on a branch `workbench/<operation>`, in a worktree under the cache directory of the user. `move_branch` moves the target after the gates. There is no state file: if the branch exists, the operation is in progress |
| `merge_commit` | Puts protected files back before it counts conflicts, so the user is never asked about them |
| `Repairs` | Finds what careless work left behind, and prints the commands that put it right. It shows one repair at a time, because each changes what the next check sees. It compares content in memory, and writes no branch except a local copy of one that only origin has |

## Releases

- [ ] Raise `VERSION` in `tooling/workbench.py`. A change that an existing `workbench.toml`, workflow or command does not survive raises the first number, or the second one before 1.0.
- [ ] Tag the commit `v<VERSION>` on `main`.
- [ ] Write a release note that says what breaks and how to update.

## Checks

```bash
python3 tooling/test_workbench.py                      # all tests, one to two minutes
python3 tooling/test_workbench.py SyncTest             # one class
python3 tooling/test_workbench.py SyncTest.test_abort  # one test
uv run --no-project --python 3.11 python tooling/test_workbench.py   # the oldest supported Python
uvx --from actionlint-py actionlint                    # after a change to a workflow
```

The tests create real repositories in the temporary directory and run the script on them. They use no network. After you add a check to the script, break it on purpose once and see its test fail.

A passing run prints `Ran <n> tests` and ends with `OK`. One that ends with `FAILED` names the test that failed, with its traceback above it.

| Test | Fails when |
|---|---|
| `DocsTest` | A setting, command, option or message is missing from the documentation, a command would open an editor, or a link leads nowhere |
| `WalkthroughTest` | A command of the walkthrough or of `AGENTS.md` fails, or prints something other than the page shows |
| `WorkflowTest` | A shell step of `sync-upstream.yml` does not work. It does not cover conditions, permissions, environments or the actions used |

GitHub runs the tests on Linux for every push, and on macOS for pull requests and runs that are started by hand.

After a change to what `status` finds or advises, also run:

```bash
python3 tooling/fuzz_workbench.py 300
```

It does random careless work in 300 small forks, follows the steps that `status` prints, and names the forks where one failed or work was lost. Look at one with `fuzz_workbench.py 1 --seed <its number> -v`, and turn what you find into a test in `RepairTest`.
