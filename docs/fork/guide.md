# Guide

How to work in a fork that uses the workbench. Commands are written as `workbench`, short for `python3 tooling/workbench.py`.

## Branches

| Branch | Contains | Who changes it |
|---|---|---|
| `upstream-mirror` | Exactly what upstream has | `sync` only |
| `integration` | Upstream plus the files that belong to the fork | `sync`, and merges of fork-only work |
| `fix/*`, `feat/*`, ... | One patch each, based on upstream | You |
| `develop` | `integration` plus the patches | You |
| `main` | Releases | `release` only |
| `candidate` | What `build` made | `build` only |
| `workbench/*` | A merge that is being prepared | The script |

Changes flow in one direction: upstream, `integration`, `develop`, `main`. NEVER merge `main` back into `develop`, except to bring back a hotfix.

## Which kind of work is it?

**A patch** is anything upstream could want. This is the default. It MUST start from `upstream-mirror`, so that it carries nothing of the fork.

**Fork-only work** manages the fork itself: `workbench.toml`, the scheduled workflow, `docs/fork/`, and deliberate differences. If in doubt, it is a patch.

### Make a patch

- [ ] Search upstream's issues, pull requests, discussions and roadmap first. The [filing guide](filing-guide.md) says what to look for.
- [ ] Start the branch and commit one logical change:

  ```bash
  git switch -c fix/thing upstream-mirror
  ```

- [ ] Take it into `develop`. Do not merge the branch, or `develop` gets commits that a later rebase of the patch duplicates:

  ```bash
  git switch develop
  git cherry-pick upstream-mirror..fix/thing
  ```

- [ ] Write both drafts while the reasons are fresh. Commit them on `integration`, like everything in `docs/fork/`, and merge that into `develop`. The file name is the branch name with `/` replaced by `-`:

  ```
  docs/fork/upstream/issue-drafts/fix-thing.md
  docs/fork/upstream/pr-drafts/fix-thing.md
  ```

- [ ] Run the last check, then file the issue and the pull request yourself:

  ```bash
  workbench check --ready fix/thing
  ```

Keep the branch. It is the source of the patch until upstream has it.

### Do fork-only work

A sync keeps `integration`'s version of protected files, and the scheduled workflow runs from `integration`. So a change to them MUST be made there:

```bash
git switch -c fork/thing integration
# commit
git switch integration && git merge fork/thing
git switch develop && git merge integration
```

Record a deliberate difference in [changes-from-upstream.md](changes-from-upstream.md).

## Take new upstream commits

```bash
workbench sync            # add --push to publish the result
git switch develop && git merge integration
workbench check
```

`sync` prepares the merge in a worktree under `~/.cache/fork-workbench/` and runs the gates there. It moves `integration` only when all blocking gates pass, and then tags it `LKG-<date>-<time>` in UTC.

If it stops at a conflict or a failed gate, the output names the worktree. Repair and commit there, then:

```bash
workbench sync --continue    # runs the gates and promotes
workbench sync --abort       # or drops the attempt
```

| Option | Use |
|---|---|
| `--to REF` | Stop at an upstream tag, branch or commit, for example the last one before a regression |
| `--skip GATE` | Leave out a gate. The result gets no LKG tag |
| `--checked TREE` | With `--to`, both as full hashes: do not run the gates, but require that the merge gives this Git tree. For the scheduled workflow |
| `--no-compare` | Do not rerun a failing gate on plain upstream |
| `--allow-deletions` | Accept a merge that deletes more files than the settings allow |
| `--allow-rewrite` | Accept that upstream rewrote its history, or drop commits that someone made on `upstream-mirror` |

## Keep patches applicable

`workbench check` fetches upstream and tests every patch branch against it. It exits with status 1 if one needs work. Add `--write` to update the table in [pr-status.md](upstream/pr-status.md), with `integration` checked out, or name branches to test only those.

| Finding | What to do |
|---|---|
| `conflicts` | `git rebase upstream/main fix/thing` |
| `landed` | Read the note. If it says that the branch can go, delete it and its drafts |
| `took it and then reverted it` | Read upstream's reason for the revert before you file it again |
| `N of M commits already upstream` | The same rebase drops them |
| `contains commits of fork history` | It was started from the wrong branch. Start again from `upstream-mirror` and cherry-pick the commits that belong to the patch |
| `more than N commits` | Split the patch, or squash it |
| `changes protected files` | Take that part out; it is fork-only work |
| `contains forbidden text` | Remove the user name, path or other pattern named, from the commit message as well |

After rebasing a patch, `develop` still has the old version of it. `workbench build` shows such differences.

## Rebuild from the patches

`workbench build` starts from `integration`, merges the patch branches one at a time, runs the gates, and moves `candidate` to the result. It refuses to replace a `candidate` that has commits of yours. It never changes `develop`, but reports how `develop` differs. A difference is work that is in no patch branch, or a patch that is outdated on one side.

A patch that conflicts is left out, and the output names the patches it conflicts with. There are three ways to deal with that:

- Put them in a working order with `order` in the settings.
- Base one patch on the other, if it needs it anyway.
- Resolve the conflict once. `workbench build --resolve` stops at the first one. Commit the resolution in the worktree it names, and run `workbench build` again. Only the conflict resolution is taken over; any other change belongs in a patch branch. Git records resolutions and reuses them (`git help rerere`), in this clone only. Recording stays switched on for the whole clone after the first use.

When the build is complete, `develop` can be replaced by it. This drops everything that only `develop` has. So first look at each file in `git diff candidate develop`, and move what you need to a patch branch or to `integration`. Then:

```bash
git branch develop-before-rebuild develop
git switch develop
git reset --keep "$(git commit-tree 'candidate^{tree}' -p develop -p candidate -m 'Rebuild develop')"
```

That commit has the built tree and both parents, so `develop` still descends from the release. `release` merges from that point: a branch that the build dropped is gone from the next release, and no force-push is needed.

From then on, change patches in their branches, and rebuild instead of cherry-picking.

## Release

```bash
workbench release --push              # tag vYYYY.MM.DD
workbench release --tag v1.4 --push
```

The branch MUST exist. If upstream's default branch has another name, create it before the first release: `git branch main upstream-mirror`.

The gates run on the merge result, not on `develop`, because a hotfix on `main` can break it. No gate can be skipped.

For a hotfix, branch from `main`, merge it there, and cherry-pick it to `develop`.

## Give the fork its own identity

Upstream cannot fix a bug in code that it has never seen. When other people use the fork, their reports MUST reach you first. You then decide what is upstream's.

| The fork has | Do |
|---|---|
| A few patches, used only by you | Nothing |
| Users other than you | Step 1 |
| Changes that upstream would not recognize, or releases of its own | Steps 1 and 2 |

All of this is fork-only work on `integration`. Record it in [changes-from-upstream.md](changes-from-upstream.md).

### Step 1: receive the reports

- [ ] Switch on Issues in the fork. GitHub switches them off in a new fork, which sends users to upstream.
- [ ] Change where the program and the project send people: bug tracker, support and chat links, `SECURITY.md`, and `.github/ISSUE_TEMPLATE/`.
- [ ] Change what the program contacts by itself: update checks, crash reports, telemetry, and files that it loads from upstream's servers. An update check that still asks upstream replaces your fork with upstream's version.
- [ ] Mark the version, for example `2.4.1+fork.3`, and show it in the output of `--version` and in crash reports.
- [ ] Say at the top of the README that this is a fork, and where to report problems.
- [ ] Add a gate, because each sync can bring such an address back:

  ```toml
  [[gate]]
  name = "contacts"
  run = "! git grep -nIiE 'github[.]com/OWNER/PROJECT|project[.]example' -- ':!LICENSE' ':!NOTICE' ':!CHANGELOG.md' ':!docs/fork' ':!workbench.toml'"
  ```

  Put upstream's repository and domains there. Exclude files where the address is right, such as credits.

Before you send a report on to upstream, reproduce it on `upstream-mirror`.

### Step 2: use a name of your own

- [ ] Read upstream's license and trademark rules. Keep its copyright and license notices; a new name does not remove them.
- [ ] Change what users see and install: program name, package name, icon, and the directories for settings and data. The last two keep both programs apart on one computer.
- [ ] Leave internal names as they are. Each renamed line conflicts whenever upstream changes it, and nobody reports a bug because of the name of a function.
- [ ] If you do rename a directory, use `git mv` in a commit of its own. Upstream's changes, and files that it adds, then follow to the new place.
- [ ] Add files that you replaced completely, such as `README.md`, to `protected`.
- [ ] If the old name must not appear at all, add a gate for it:

  ```toml
  [[gate]]
  name = "old-name"
  run = "! git grep -nIi 'oldname' -- ':!LICENSE' ':!NOTICE' ':!docs/fork' ':!workbench.toml'"
  ```

When one of these gates fails after a sync, its output shows the lines. Change them in the worktree, commit, and run `workbench sync --continue`.

Patches stay in upstream's form, so they can still be sent there. `patches.branches`, `ignore` and `order` select which of them `build` puts into your version.

## Undo a sync

```bash
workbench rollback            # undo the newest sync
workbench rollback --list
workbench rollback --tag LKG-20260803-203600
```

`integration` returns to the nearest LKG tag from before that sync. Your own commits since then are removed too, and the output has the command that brings them back.

The next sync merges the same upstream commits again. Add a gate that catches the problem before that, or use `--to`.

## Settings

`workbench.toml` is read from the checkout the command runs in. A misspelled setting is an error.

| Setting | Default | Meaning |
|---|---|---|
| `upstream_remote`, `upstream_branch` | `upstream`, `main` | What to follow |
| `origin_remote` | `origin` | Where `--push` goes |
| `protected` | none | Files and directories, not patterns, that a sync leaves as `integration` has them |
| `max_deleted_files`, `max_deleted_percent` | 100, 50 | A merge that deletes more than either needs consent |

`[branches]` renames `mirror`, `integration`, `develop`, `release` or `candidate`.

`[patches]`:

| Setting | Default | Meaning |
|---|---|---|
| `branches` | `fix/*`, `feat/*`, `perf/*`, `refactor/*`, `test/*`, `docs/*`, `chore/*` | Which branches are patches |
| `ignore` | none | Exceptions, as patterns |
| `order` | none | Branches that `build` merges first, in this order. The rest follow by name |
| `max_commits` | 3 | Report a longer branch |
| `forbidden` | none | Regular expressions that must not match an added line or a commit message |
| `drafts` | `docs/fork/upstream` | Where the drafts and `pr-status.md` are |
| `pr_sections` | Summary, Linked Issue, Type of Change, How to Test | Headings that `check --ready` requires. Set them to those of upstream's pull request template |

`[[gate]]`, one section per gate, run in the order written:

| Setting | Default | Meaning |
|---|---|---|
| `name` | required | Used in the output and by `--skip` |
| `run` | required | A shell command, run at the top of a clean checkout |
| `blocking` | `true` | `false` reports a failure without stopping |
| `timeout` | 3600 | Seconds until the command and everything it started is stopped |
| `fork_only` | `false` | `true` for a gate that upstream itself cannot pass, such as one for the fork's name. `check --ready` leaves it out, and a sync does not compare it with upstream |

### Write good gates

- Verify the lockfile first, with a command that cannot change it: `npm ci`, `pnpm install --frozen-lockfile`, `uv lock --check`, `cargo check --locked`.
- Use the linter and the test runner upstream uses. If upstream does not pass its own linter, set `blocking = false` rather than removing the gate.
- The checkout is new each time, so a gate has to install what it needs. The package managers' own caches keep this fast. `$WORKBENCH_ROOT` is the checkout the command was started from, for example for a virtual environment: `"$WORKBENCH_ROOT/.venv/bin/python" -P -m pytest`. The `-P` keeps Python from importing a file that upstream put in the checkout (or one that the gate wrote there), under a name of a module that the command imports. A gate that upstream can add files to MUST write it in every Python command.
- In `a | b` the shell reports only the result of `b`. Do not pipe a test run into another command.
- `CI=true` is set unless the environment already has a value.

## Scheduled sync on GitHub

`.github/workflows/sync-upstream.yml` syncs every night, checks the patches, and opens an issue when something fails.

- [ ] Set the repository variable `UPSTREAM_URL` to the address of upstream. Nothing runs without it.
- [ ] Make `develop` the default branch. GitHub runs schedules from the default branch only.
- [ ] Create an environment named `sync` and restrict it to the branch `develop`. Add the secret `SYNC_TOKEN` to it, not to the repository: a fine-grained token for this repository only, with write access to Contents and Workflows. The built-in token cannot push a sync in which upstream changed a workflow.
- [ ] Enable Actions and Issues. GitHub disables both in a new fork.
- [ ] Add the steps that install the toolchain to the `gates` job.
- [ ] Start it once by hand and read the log: `gh workflow run sync-upstream.yml`

The `gates` job runs upstream's code and holds no token that can write. It passes on two names: the upstream commit, and the Git tree that passed the gates. The `publish` job holds the token and runs none of upstream's code. It fetches upstream, repeats the merge, and pushes only if it gets the same tree (`sync --to COMMIT --checked TREE`). Keep it that way when you change the workflow.

Hostile upstream code can still make its own gates pass, as it can on any machine. It cannot push anything but the merge of a real upstream commit.

Upstream's own workflows reach `integration` and can read secrets of the repository when they run there. That is why the token belongs in the environment. Read changes under `.github/workflows/` before you merge `integration` into `develop`, or add that directory to `protected`.

GitHub disables the schedule of a public repository after 60 days without activity in it.

## Adopt the workbench in a fork that has these branches

- [ ] Run `init` in a clone, as the README of the template shows. It finds `upstream-mirror` and `integration`, and puts its files on the new branch `fork/workbench`. It replaces an older `sync-upstream.yml` there, brings along your files in `docs/fork/`, also if only `develop` had them, and changes no other branch.
- [ ] On `fork/workbench`, remove the scripts that this replaces, for example `git rm -r tooling/sync-upstreams`.
- [ ] Copy the old list of protected files and the old gates to `workbench.toml`.
- [ ] Run `workbench gates`. It MUST pass.
- [ ] Merge `fork/workbench` into `integration`, and `integration` into `develop`.
- [ ] Run `workbench check`. Expect findings if patches were not tested against upstream before.

## Update the workbench

`workbench --version` names the version in the fork. Read the release notes of the template from there to the new version: they say what breaks and what to change.

```bash
git switch integration
cp ../fork-workbench-template/tooling/workbench.py tooling/workbench.py
git commit -am "Update the workbench" && git switch develop && git merge integration
```
