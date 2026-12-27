# Fork management

This project is a fork. This page says how to work in it, for people and for AI agents. Upstream does not have this directory, and a sync never changes it.

## Rules

1. Run `git branch --show-current` before you commit, and put the change where it belongs:

   | The change | Start from | Then |
   |---|---|---|
   | Upstream could want it (a **patch**). If in doubt, it is one | `git switch -c fix/thing upstream-mirror` | [Make a patch](guide.md#make-a-patch) |
   | Only this fork wants it: its name, settings, this directory | `git switch -c fork/thing integration` | [Do fork-only work](guide.md#do-fork-only-work) |

   To correct something, start again from the same place: a typo in the fork's own README is fork-only work, also if you see it on `develop`.

2. NEVER commit to `upstream-mirror`, `candidate`, `workbench/*` or `main`. The script moves them. The one exception is a [hotfix](guide.md#release) on `main`.
3. Merge in one direction only: `integration` into `develop`, and `develop` into `main` with `release`. NEVER merge `develop` into `integration`, which takes every patch along, and NEVER merge either one into a patch branch.
4. Run `tooling/workbench.py` from `develop` or `integration`. A patch branch does not have it.
5. An exit status other than 0 means that it is not done. Do the steps in the last lines of the output. If there are none, search the [runbook](runbook.md) for the message. A `warning:` needs an answer too.
6. NEVER weaken or skip a gate to get past it. Repair the cause.

An AI agent also MUST NOT do these unless a person asked for that very step: open an issue or pull request upstream, push, release, roll back, force a push, or use `--allow-rewrite`, `--allow-deletions` or `--skip`.

## Commands

```bash
git switch develop
python3 tooling/workbench.py status                  # what is waiting where; changes nothing
python3 tooling/workbench.py check                   # which patches still fit upstream
python3 tooling/workbench.py gates develop           # build and test develop in a clean checkout
python3 tooling/workbench.py sync                    # take new upstream commits into integration
python3 tooling/workbench.py build                   # put integration and all patches together
python3 tooling/workbench.py release --tag v1.0      # merge develop into main and tag it
```

`python3 tooling/workbench.py <command> --help` lists the options. Exit status 0 is success, 1 a failure or a patch that needs work, 2 a wrong argument. `check --json` prints the result for a program.

## Files

| File | Read it to |
|---|---|
| [walkthrough.md](walkthrough.md) | Do everything once, from the first clone to an update and a release |
| [guide.md](guide.md) | Do one task, or look up a setting |
| [runbook.md](runbook.md) | Understand an error message |
| [filing-guide.md](filing-guide.md) | Write an issue or pull request that upstream accepts |
| [changes-from-upstream.md](changes-from-upstream.md) | Know why the fork differs where it does so on purpose |
| [upstream/pr-status.md](upstream/pr-status.md) | See the state of every patch branch |
| [upstream/issue-drafts/](upstream/issue-drafts/), [upstream/pr-drafts/](upstream/pr-drafts/) | Find the text to file upstream, one file per patch branch |

## Tell your AI agent

An agent does not find this page by itself. Put this line into the file that it reads at the start, such as `AGENTS.md` or `CLAUDE.md`, as fork-only work:

```
This is a fork. Before you create a branch, commit, merge or release, read docs/fork/README.md and follow its rules.
```

The [license](LICENSE) in this directory covers the workbench: `tooling/workbench.py`, `.github/workflows/sync-upstream.yml` and the documentation here. It does not change the license of the project, or of your patches.
