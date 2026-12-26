# Fork Workbench

Turn an upstream project into a fork that you can maintain and publish, without losing the way back.

- **Take in upstream.** New commits are merged, checked by your own gates, and accepted only if they pass.
- **Curate the changes.** Each change is a branch of its own, tested against the newest upstream and ready to be sent there.
- **Publish the result.** `main` is upstream plus the changes you chose, tested as a whole and tagged. Once it has users, [bug reports come to you](docs/fork/guide.md#give-the-fork-its-own-identity) and not to upstream, under its name or your own.

One Python script does the work. It needs Python 3.11 and Git 2.38, installs nothing, and never switches the branch you have checked out.

## The problem

Patches rot quietly. In one fork with 97 patch branches, 92 merged cleanly into upstream on the day of the last sync. After 1,260 more upstream commits, 21 did. A fork that only tests its merged branch does not notice this until someone tries to file one of those patches.

## Quick start

```bash
git clone https://github.com/jdmanring/fork-workbench-template
cd <a clone of your fork>
python3 ../fork-workbench-template/tooling/workbench.py init --upstream <url of the original project>

git switch integration
$EDITOR workbench.toml                  # review the gates that init suggested
python3 tooling/workbench.py gates      # they must pass before the first sync
python3 tooling/workbench.py sync
```

`init` creates the branches `upstream-mirror`, `integration` and `develop`, and commits the script, its settings, a workflow and the documentation in `docs/fork/`. It leaves your existing branches alone, and stops if upstream already has a file by one of those names. In a fork that has these branches, it puts its files on `fork/workbench` for you to review.

## How it works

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
| A gate fails after a sync | `integration` does not move. The gate runs again on plain upstream, and the output says whether upstream or the fork is the cause. |
| A merge conflicts | It waits in a separate worktree. Resolve it there and run `sync --continue`; the gates still have to pass. |
| Upstream changes a file that belongs to the fork | The fork's version is kept, and the output names the file. |
| Upstream deletes much of its tree, or rewrites its history | The sync stops and asks for consent. |
| A gate edits tracked files, as `npm install` does to a lockfile | The gate counts as failed. |
| A gate makes a commit | The gate counts as failed. Only the commit that was checked is promoted. |
| A gate is skipped | No last-known-good tag is made. |
| Two patches break a gate only in combination | `build` bisects to the patch that introduced the failure. |
| Upstream merged a patch as a squash or a rebase | `check` recognizes it by content and says that the branch can go. |
| Upstream's test suite is hostile | In the scheduled workflow, the job that runs it has no token that can write. |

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

## Documentation

- [docs/fork/guide.md](docs/fork/guide.md): branches, daily work, settings, scheduled sync
- [docs/fork/filing-guide.md](docs/fork/filing-guide.md): writing issues and pull requests that upstream accepts
- [docs/fork/runbook.md](docs/fork/runbook.md): what to do about each error message
- [CONTRIBUTING.md](CONTRIBUTING.md): working on this template

## License

[MIT](LICENSE). `init` copies the license text along with the files. It covers the workbench only, not the project that it manages.
