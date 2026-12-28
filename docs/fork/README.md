# Fork management

This project is a fork of another project, which is called **upstream**. This page says how to work in the fork, for people and for AI agents. Read it before you edit a file.

## Before you edit a file

NEVER edit a file while `git branch --show-current` says `develop` or `main`.

Several jobs? Do them one at a time, each on a **new branch of its own**, and commit before you start the next. A bug fix never goes on the branch of a README correction. Find the job here, and run its first command **before** the first edit:

| You were asked to | First command | Then follow |
|---|---|---|
| Fix a bug in a version already released, such as v1.0.1 for v1.0, without the other work that is waiting | `git switch -c hotfix/thing main` | [Hotfix](guide.md#hotfix) |
| Fix a bug, add a feature, change the code | `git switch -c fix/thing upstream-mirror` | [Make a patch](guide.md#make-a-patch) |
| Change the fork's own name, README, settings or this directory, or correct a typo there | `git switch -c fork/thing integration` | [Do fork-only work](guide.md#do-fork-only-work) |
| Bring in what is new upstream, update, merge upstream | `python3 tooling/workbench.py sync` | [Take new upstream commits](guide.md#take-new-upstream-commits) |
| Take out, drop or undo one of our changes | `git log --oneline --no-merges integration..develop` | [Remove a patch from the fork](guide.md#remove-a-patch-from-the-fork) |
| Undo an update from upstream | `git log --oneline --first-parent --merges integration` | [Undo a sync](guide.md#undo-a-sync) |
| Release, publish | `python3 tooling/workbench.py build` | [Release](guide.md#release) |
| Send a change to upstream | `python3 tooling/workbench.py check --ready fix/thing` | [Filing guide](filing-guide.md) |
| Resolve a conflict | `git status` | [Resolve a conflict](runbook.md#resolve-a-conflict) |
| Deal with an error or a warning | `python3 tooling/workbench.py status` | [Runbook](runbook.md) |

`tooling/workbench.py` is on `develop`: run `git switch develop` first.

## Rules

1. **Two kinds of change.** If upstream could want it, it is a **patch**, and its branch starts from `upstream-mirror`. If only this fork wants it, it is **fork-only work**, and its branch starts from `integration`. If in doubt, it is a patch. `develop` collects both. NEVER make either one there.
2. **One direction.** Upstream comes in through `sync` alone. Then `integration` is merged into `develop`, and `release` merges `develop` into `main`. NEVER run `git merge` or `git pull` with an upstream branch. NEVER merge `develop` into `integration`, or either one into a patch branch. NEVER rebase a patch onto either one.
3. **Hands off.** NEVER commit to `upstream-mirror`, `candidate`, `workbench/*` or `main`. The script moves them. The one exception is a [hotfix](guide.md#hotfix) on `main`.
4. **Where you stand.** A patch branch has neither the script nor these pages, because upstream does not have them. Run `git switch develop` to use the script. To read a page from any branch: `git show develop:docs/fork/guide.md`.
5. **Finished means exit status 0 and no `warning:`.** If the last lines of the output are numbered steps, do them as they are, and run `status` again until it prints no `warning:`. Otherwise search the [runbook](runbook.md) for the message.
6. **Prove it.** Before you say that a job is done, run `git switch develop` and `python3 tooling/workbench.py status`, and copy its output into your report. After a release, `develop -> main` MUST say `0 commits waiting`, and `git tag --points-at main` MUST name the release. NEVER report a step that you did not run.
7. **Gates.** A gate is a test that must pass before a branch moves. NEVER weaken or skip one to get past it. Repair the cause.

An AI agent MUST NOT do these unless a person asked for that very step: open an issue or pull request upstream, push, release, roll back, force a push, or use `--allow-rewrite`, `--allow-deletions` or `--skip`.

`python3 tooling/workbench.py <command> --help` lists the options. Exit status 1 is a failure or a patch that needs work, 2 a wrong argument. `check --json` prints the result for a program.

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

An agent does not find this page by itself. Put these lines into the file that it reads at the start, such as `AGENTS.md` or `CLAUDE.md`, as fork-only work:

```
This is a fork, and each kind of change belongs on another branch.
Before you edit a file, run: git show develop:docs/fork/README.md
Find each job in its table, and run the command given there first.
```

Do not take an agent's word for its work. Agents have reported releases that did not exist. Rule 6 has the commands that show it, and `git log --graph --oneline --all` shows where each commit went.

The [license](LICENSE) in this directory covers the workbench: `tooling/workbench.py`, `.github/workflows/sync-upstream.yml` and the documentation here. It does not change the license of the project, or of your patches.
