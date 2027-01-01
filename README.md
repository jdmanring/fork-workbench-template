# Fork Workbench

Keep your own version of somebody else's project, and still take in its updates as they come.

[![Tests on main](https://github.com/jdmanring/fork-workbench/actions/workflows/test.yml/badge.svg?branch=main)](https://github.com/jdmanring/fork-workbench/actions/workflows/test.yml) [![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

A version like that is called a **fork**. The original project is called **upstream**.

- **Take in upstream.** New code is merged, checked by your own tests, and accepted only if they pass.
- **Keep each change separate.** Each one is a branch of its own, ready to be sent to upstream.
- **Publish the result.** `main` is upstream plus the changes you chose, tested as a whole.

It is a method, written down step by step, and one Python script that does the error-prone parts.

| You want to | Go to |
|---|---|
| Learn it, from the first clone to a release | [Walkthrough](docs/fork/walkthrough.md) |
| Set up your fork now | [Set up a fork](#set-up-a-fork) |
| Let an AI assistant do it | Tell it: *"Read the file AGENTS.md at https://github.com/jdmanring/fork-workbench, and set up my fork with it."* |
| Do one task, or look up a setting | [Guide](docs/fork/guide.md) |
| Understand an error message | [If it fails](#if-it-fails) |

## What works today

- The script works on Linux and macOS. The tests run on Linux for every push, and on macOS for pull requests and runs started by hand.
- Windows is untested.
- The scheduled update on GitHub is tested only by running its steps on local repositories. It has not yet run in a real fork.
- There is no published release yet. The script already calls itself 0.1.0, and the first release will use that number. Until then, use the newest state of `main`.

## When to use something else

Use Fork Workbench if you change a project and want to follow its updates for a long time. Otherwise:

- To keep a fork identical to upstream, use the "Sync fork" button on GitHub or [wei/pull](https://github.com/wei/pull). Both need less setup.
- To keep all your changes in one stack of commits and rebase it on each update, use [StGit](https://github.com/stacked-git/stgit). It has less to set up, but it rewrites the history of the branch each time.
- To carry patches as files rather than branches, use [quilt](https://savannah.nongnu.org/projects/quilt) or `gbp pq`.
- To move code between repositories with different layouts, use [Copybara](https://github.com/google/copybara) or [Josh](https://github.com/josh-project/josh).

## Requirements

- Linux or macOS
- Python 3.11 or newer, and Git 2.38 or newer. The script installs nothing.
- A full clone of your fork, not one made with `--depth`

## Set up a fork

Fork the project on its host first, with the Fork button on its page, and clone your own copy. Steps 2 to 5 run inside that clone; step 1 puts the workbench beside it, never inside it.

**1. Get the workbench,** beside the clone of your fork:

```bash
git clone https://github.com/jdmanring/fork-workbench
```

You now have the folder `fork-workbench`.

**2. Install it into your fork.** Fill in your folder and the address of the original project:

```bash
cd <your clone of your fork>
python3 ../fork-workbench/tooling/workbench.py init --upstream <address of the original project>
```

You see `Created upstream-mirror` and `Created develop.` Your existing branches stay as they are.

**3. Choose your gates.** A **gate** is a command that must succeed before a branch moves, such as a build or a test. They are in `workbench.toml` on the branch `integration`:

```bash
git switch integration
```

Open `workbench.toml`. Leave what is there, and make sure that it ends with the commands that build or test your project, in this form:

```toml
[[gate]]
name = "test"
run = "python3 -P -m unittest"
```

Then try them:

```bash
python3 tooling/workbench.py gates
```

You see `passed:` and the names of your gates.

**4. Save this state:**

```bash
git commit -am "Set the gates"
git tag LKG-start
git switch develop
git merge --no-edit integration
```

**5. Look at the result:**

```bash
python3 tooling/workbench.py status
```

You see how many commits wait between the branches, and no `warning:`.

Does your fork already have changes of its own? Bring them in first, with [Bring in changes you already have](docs/fork/guide.md#bring-in-changes-you-already-have). If it has none, go on to [make your first change](docs/fork/walkthrough.md#4-make-your-first-change).

## If it fails

| Message | Cause | Do this |
|---|---|---|
| `git clone` says `Could not resolve host`, `Repository not found` or `git: command not found` | No network, a wrong address, or Git is not installed | Compare `git --version` with [Requirements](#requirements), then run the command again |
| `run this inside a clone of your fork` | You are in another folder | `cd` into the clone of your fork |
| `this clone is shallow` | It was made with `--depth` | `git fetch --unshallow` |
| `upstream already has ... which this would overwrite` | Upstream has files with the same names | Fork Workbench does not fit this project as it is. [Tell us](https://github.com/jdmanring/fork-workbench/issues) |
| `already set up` | `init` ran before | Continue with step 3 |
| `no gates are configured` | `workbench.toml` has no gate | Do step 3 |
| `can't open file ... tooling/workbench.py` | You are on a branch without the script | `git switch develop` |
| `gate ... failed` | Your build or test did not succeed | Read the lines above the message, and repair the cause |

Every other message is in the [runbook](docs/fork/runbook.md).

## How it works

Read this diagram from left to right: upstream's new code enters on the
left, and your release comes out on the right. Your own changes join
from below. Each name is a branch. An arrow is a merge into the branch
on its right, except the first, which copies upstream into
`upstream-mirror`.

At a box in brackets, `[ merge + gates ]`, the script puts both sides
together and runs your tests. The code moves on only if they pass.

```
upstream/main ──> upstream-mirror ──> [ merge + gates ] ──> integration ──> develop ──> [ merge + gates ] ──> main
                        │                                                      ↑
                        └── fix/a, feat/b, ...  one branch per patch ──────────┘
                                   │
                                   └──> pull requests to upstream
```

| Command | What it does |
|---|---|
| `init` | Sets up the branches, settings and files in a fork |
| `status` | Shows how far each branch is behind the one before it |
| `sync` | Merges new upstream commits into `integration`, if the gates pass, and tags the result as last known good |
| `check` | Test-merges every patch branch into the newest upstream and lists what needs work |
| `check --ready` | Also requires complete issue and pull request drafts, and runs the gates on upstream plus the patch |
| `build` | Rebuilds a `candidate` branch from `integration` plus every patch, and compares it with `develop` |
| `release` | Merges `develop` into `main`, if the gates pass on the result, and tags it |
| `rollback` | Returns `integration` to an earlier last-known-good tag |
| `gates` | Runs the gates on a clean checkout of any commit |

A **gate** is a shell command from `workbench.toml`, such as a build or a test run. `sync`, `build` and `release` refuse to run when none is configured.

## What it guards against

These are the usual ways to lose work or to release something broken, and what the script does about each. You do not need to know this table to start.

| Situation | What happens |
|---|---|
| A gate fails after a sync | `integration` does not move. The gate runs again on plain upstream, to show whether the failure is there without the fork too. |
| A merge conflicts | It waits in a separate worktree. Resolve it there and run `sync --continue`; the gates still have to pass. |
| Upstream changes a file that belongs to the fork | The fork's version is kept, and the output names the file. |
| Upstream deletes much of its tree, or rewrites its history | The sync stops and asks for consent. |
| A gate edits tracked files, as `npm install` does to a lockfile | The gate counts as failed. |
| A gate makes a commit | The gate counts as failed. The new commit was never tested, so it must not go on. |
| A gate is skipped | No last-known-good tag is made. |
| Two patches break a gate only in combination | `build` bisects to the patch that introduced the failure. |
| Upstream merged a patch as a squash or a rebase | `check` recognizes it by content and says that the branch can go. |
| Someone merges upstream by hand | On `develop`, `release` refuses. On `integration`, `status`, `sync`, `build` and `release` warn. Both print the commands that put it right. |
| Someone works on `develop` itself instead of a branch, or merges `develop` into `integration` | `status`, `sync`, `build` and `release` name the files or the patch, and the guide has the way back. |
| Upstream's test suite is hostile | In the scheduled workflow, the job that runs it has no token that can write. |

## Why each change has its own branch

Patches rot quietly. In one fork with 97 patch branches, 92 merged cleanly into upstream at its last sync. After upstream had moved on by about 1,260 commits, 21 still did. A fork that only tests its merged branch does not notice this until someone tries to file one of those patches.

## Limits

- GitHub is assumed only by the workflow file. The script works with any Git host.
- Conflict resolutions are recorded in the clone where they were made. CI does not have them.
- `check` finds out whether a patch still fits into the newest upstream without a conflict. It does not run your tests, so the patch can still be broken. `check --ready` runs them too.
- Gates run upstream's code. On your own machine it has your permissions, as with any build of upstream.
- The workbench does not rename a project for you. It keeps a rename intact while upstream changes, and a gate shows where the old name comes back.

## Documentation

Everything in `docs/fork/` is copied into your fork.

| Read | To |
|---|---|
| [Walkthrough](docs/fork/walkthrough.md) | Do everything once, in order |
| [Guide](docs/fork/guide.md) | Do one task, or look up a setting |
| [Runbook](docs/fork/runbook.md) | Understand an error message |
| [Filing guide](docs/fork/filing-guide.md) | Write issues and pull requests that upstream accepts |
| [Fork management](docs/fork/README.md) | See the rules on one page, for people and AI agents working in the fork |
| [AGENTS.md](AGENTS.md) | Let an AI assistant set up your fork |

## Help, security, contributing, license

- **Report a bug:** [open an issue](https://github.com/jdmanring/fork-workbench/issues). Say what you ran, what it printed, and your system.
- **Report a vulnerability,** such as a way to run code through a branch name: [in private](https://github.com/jdmanring/fork-workbench/security/advisories/new), never as an issue. [SECURITY.md](SECURITY.md) says what counts.
- **Change the workbench itself:** see [CONTRIBUTING.md](CONTRIBUTING.md).
- **License:** [MIT](LICENSE). You may use, change and sell it, if the license text stays with it. `init` copies that text into your fork. It covers the workbench only, not the project that it manages.

This project is made with the assistance of AI tools.
