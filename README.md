# Fork Workbench

Turn an upstream project into a fork that you can maintain and publish, without losing the way back.

- **Take in upstream.** New commits are merged, checked by your own tests, and accepted only if they pass.
- **Keep each change separate.** Each one is a branch of its own, tested against the newest upstream and ready to be sent there.
- **Publish the result.** `main` is upstream plus the changes you chose, tested as a whole and tagged, under upstream's name or your own.

It is a method, written down step by step, and one Python script that does the error-prone parts. The script needs Python 3.11 and Git 2.38 and installs nothing.

**[Start with the walkthrough.](docs/fork/walkthrough.md)** It goes from the first clone to a released fork that has taken in an update, with every command.

## Set up a fork

The short version, for those who know the method. You need a full clone, not a shallow one.

```bash
git clone https://github.com/jdmanring/fork-workbench-template
cd <your clone of your fork>
python3 ../fork-workbench-template/tooling/workbench.py init --upstream <address of the original project>
git switch integration
# review the gates in workbench.toml, then
python3 tooling/workbench.py gates
git commit -am "Set the gates"
git tag LKG-start
git switch develop
git merge --no-edit integration
```

`init` creates the branches `upstream-mirror`, `integration` and `develop`, and commits the script, its settings, a workflow and the documentation in `docs/fork/`. Your existing branches stay as they are, so [bring in the changes](docs/fork/guide.md#bring-in-changes-you-already-have) that you already have on `main`. It stops if upstream has a file by one of those names. In a fork that has these branches, it puts its files on `fork/workbench` for you to review.

## How it works

What upstream made, what makes the fork yours, and each of your changes stay on separate branches until they are put together and tested:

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

| Situation | What happens |
|---|---|
| A gate fails after a sync | `integration` does not move. The gate runs again on plain upstream, to show whether the failure is there without the fork too. |
| A merge conflicts | It waits in a separate worktree. Resolve it there and run `sync --continue`; the gates still have to pass. |
| Upstream changes a file that belongs to the fork | The fork's version is kept, and the output names the file. |
| Upstream deletes much of its tree, or rewrites its history | The sync stops and asks for consent. |
| A gate edits tracked files, as `npm install` does to a lockfile | The gate counts as failed. |
| A gate makes a commit | The gate counts as failed. Only the commit that was checked is promoted. |
| A gate is skipped | No last-known-good tag is made. |
| Two patches break a gate only in combination | `build` bisects to the patch that introduced the failure. |
| Upstream merged a patch as a squash or a rebase | `check` recognizes it by content and says that the branch can go. |
| Someone merges upstream by hand | On `develop`, `release` refuses. On `integration`, `status` and others warn. Both print the commands that put it right. |
| Someone works on `develop` instead of on a branch, or merges `develop` into `integration` | `status`, `sync`, `build` and `release` name the files or the patch, and the guide has the way back. |
| Upstream's test suite is hostile | In the scheduled workflow, the job that runs it has no token that can write. |

## Why each change has its own branch

Patches rot quietly. In one fork with 97 patch branches, 92 merged cleanly into upstream on the day of the last sync. After 1,260 more upstream commits, 21 did. A fork that only tests its merged branch does not notice this until someone tries to file one of those patches.

## When to use something else

- To keep a fork identical to upstream, use the "Sync fork" button on GitHub or [wei/pull](https://github.com/wei/pull). Both need less setup.
- To carry patches as files rather than branches, use [quilt](https://savannah.nongnu.org/projects/quilt), [StGit](https://github.com/stacked-git/stgit) or `gbp pq`.
- To move code between repositories with different layouts, use [Copybara](https://github.com/google/copybara) or [Josh](https://github.com/josh-project/josh).

## Limits

- GitHub is assumed only by the workflow file. The script works with any Git host.
- Conflict resolutions are recorded in the clone where they were made. CI does not have them.
- A clean merge in `check` means that the text applies. Only `check --ready` runs the gates on it.
- Gates run upstream's code. On your own machine it has your permissions, as with any build of upstream.
- The workbench does not rename a project for you. It keeps a rename intact while upstream changes, and a gate shows where the old name comes back.
- Windows is untested.
- The scheduled workflow is tested by running its steps on local repositories. It has not yet run on GitHub in a real fork.

## Documentation

Everything in `docs/fork/` is copied into your fork.

| Read | To |
|---|---|
| [Walkthrough](docs/fork/walkthrough.md) | Do everything once, in order |
| [Guide](docs/fork/guide.md) | Do one task, or look up a setting |
| [Runbook](docs/fork/runbook.md) | Understand an error message |
| [Filing guide](docs/fork/filing-guide.md) | Write issues and pull requests that upstream accepts |
| [Fork management](docs/fork/README.md) | See the rules on one page, for people and AI agents working in the fork |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Work on this template |

## License

[MIT](LICENSE). `init` copies the license text along with the files. It covers the workbench only, not the project that it manages.
