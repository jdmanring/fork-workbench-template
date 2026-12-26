# Contributing to the template

This file is about the template itself. For work in a fork that uses it, see [docs/fork/guide.md](docs/fork/guide.md).

## Rules

- `tooling/workbench.py` MUST run with the standard library of Python 3.11 alone.
- A command MUST NOT change the user's checkout, except to move a branch that is checked out and has no conflicting changes.
- A failure MUST end in a non-zero exit status and a message that names the next step.
- Every change in behavior MUST come with a test that fails without it.
- `init` copies `docs/fork/`, the script and `sync-upstream.yml` into forks. Nothing else in this repository reaches them.

## Checks

```bash
python3 tooling/test_workbench.py                      # all tests, about 40 seconds
python3 tooling/test_workbench.py SyncTest             # one class
python3 tooling/test_workbench.py SyncTest.test_abort  # one test
```

The tests create real repositories in the temporary directory and run the script on them. They use no network.
