# Contributing to the template

This file is about the template itself. For work in a fork that uses it, see [docs/fork/guide.md](docs/fork/guide.md).

## Rules

- `tooling/workbench.py` MUST run with the standard library of Python 3.11 alone.
- A command MUST NOT change the user's checkout, except to move a branch that is checked out and has no conflicting changes.
- A failure MUST end in a non-zero exit status and a message that names the next step.
- Every change in behavior MUST come with a test that fails without it.
- The commands and the output in `docs/fork/walkthrough.md` are run by `WalkthroughTest`. A comment in a block, such as `# edit widget.py`, stands for what the reader does, and the test has to know it.
- `init` copies `docs/fork/`, the script and `sync-upstream.yml` into forks. Nothing else in this repository reaches them.

## Releases

- [ ] Raise `VERSION` in `tooling/workbench.py`. A change that an existing `workbench.toml`, workflow or command does not survive raises the first number, or the second one before 1.0.
- [ ] Tag the commit `v<VERSION>` on `main`.
- [ ] Write a release note that says what breaks and how to update.

## Checks

```bash
python3 tooling/test_workbench.py                      # all tests, one to two minutes
python3 tooling/test_workbench.py SyncTest             # one class
python3 tooling/test_workbench.py SyncTest.test_abort  # one test
```

The tests create real repositories in the temporary directory and run the script on them. They use no network.

After a change to what `status` finds or advises, also run:

```bash
python3 tooling/fuzz_workbench.py 300
```

It does random careless work in 300 small forks, follows the steps that `status` prints, and names the forks where one failed or work was lost. Look at one with `fuzz_workbench.py 1 --seed <its number> -v`, and turn what you find into a test in `RepairTest`.
