# Guide

Every task in a fork that uses the workbench, and every setting. New here? Do the [walkthrough](walkthrough.md) once first.

| I want to | Section |
|---|---|
| Decide where a change belongs | [Branches](#branches) |
| Change something | [Make a patch](#make-a-patch), [Do fork-only work](#do-fork-only-work) |
| Repair a commit made on the wrong branch | [Move work out of develop](#move-work-out-of-develop), [Take a patch out of integration](#take-a-patch-out-of-integration) |
| Make a change that needs one of my other changes | [A patch that builds on another](#a-patch-that-builds-on-another) |
| Have fewer conflicts | [Write patches that seldom conflict](#write-patches-that-seldom-conflict) |
| Bring in changes from before the workbench | [Bring in changes you already have](#bring-in-changes-you-already-have) |
| Get what is new upstream | [Take new upstream commits](#take-new-upstream-commits), [Undo a sync](#undo-a-sync) |
| Keep my patches working | [Keep patches applicable](#keep-patches-applicable), [Rebuild from the patches](#rebuild-from-the-patches) |
| Get rid of a change | [Remove a patch from the fork](#remove-a-patch-from-the-fork), [Take a patch out of integration](#take-a-patch-out-of-integration) |
| Give the users of a release a fix, now | [Hotfix](#hotfix) |
| Publish | [Release](#release), [Give the fork its own identity](#give-the-fork-its-own-identity) |
| Have it run by itself | [Scheduled sync on GitHub](#scheduled-sync-on-github) |
| See where the fork stands | [Look at the state of the fork](#look-at-the-state-of-the-fork) |
| Look up a setting | [Settings](#settings), [Write good gates](#write-good-gates) |
| Look up an option, or its default | [Command line](#command-line) |
| Install or update the workbench | [Adopt the workbench](#adopt-the-workbench-in-a-fork-that-has-these-branches), [Update the workbench](#update-the-workbench) |
| Resolve a conflict | [Runbook: Resolve a conflict](runbook.md#resolve-a-conflict) |
| Understand an error message | [Runbook](runbook.md) |

Commands in a block are complete and are run from the top of the clone. In a sentence, `sync` is short for `python3 tooling/workbench.py sync`.

## Branches

| Branch | Contains | Who changes it |
|---|---|---|
| `upstream-mirror` | Exactly what upstream has | `sync` only |
| `integration` | Upstream plus the files that belong to the fork | `sync`, and merges of fork-only work |
| `fix/*`, `feat/*`, ... | One patch each, based on upstream | You |
| `develop` | `integration` plus the patches | You |
| `main` | Releases | `release`, and merges of hotfixes |
| `candidate` | What `build` made | `build` only |
| `workbench/*` | A merge that is being prepared | The script |

Changes flow in one direction: upstream, `integration`, `develop`, `main`. NEVER merge the other way, such as `develop` into `integration`, not even for a small correction.

Every change is one of two kinds. Ask: could upstream want it?

| | Patch | Fork-only work |
|---|---|---|
| Upstream | Could want it. If in doubt, it is a patch | Would not want it |
| Examples | A bug fix, a feature, a faster loop | The fork's name, `workbench.toml`, `docs/fork/`, the scheduled workflow |
| Starts from | `upstream-mirror` | `integration` |
| Goes to | `develop`, and to upstream | `integration`, and from there to `develop` |

The script and its settings are on `integration`, `develop` and, after the first release, `main`. They are not on a patch branch, which holds nothing of the fork. Run `git switch develop` before you use them.

## Look at the state of the fork

```bash
python3 tooling/workbench.py status
```

It moves no branch and runs no gate. The lines mean:

| Line | Meaning |
|---|---|
| `upstream/main -> integration: 3 commits waiting` | Upstream has three commits that the fork does not have. The number is from the last fetch; `sync` takes them in |
| `integration -> develop: 2 commits waiting` | `develop` lacks them. Run `git switch develop`, then `git merge --no-edit integration` |
| `develop -> main: 5 commits waiting` | Work that is not released yet |
| `newest LKG: LKG-20260803-203600` | The last state of `integration` that passed every gate |
| `gates: build, test` | The gates in `workbench.toml` |
| `a sync is waiting in ...` | A sync has stopped. Finish it with `sync --continue`, or drop it with `sync --abort`. The same goes for `build` and `release` |
| `warning: ...` | Something is on the wrong branch. Do the numbered steps, and run `status` again |

To run the gates without moving a branch, name what to test. Without a name, it is the commit you are on. Uncommitted changes are not tested:

```bash
python3 tooling/workbench.py gates develop
```

`gates --skip NAME` leaves one out.

## Make a patch

- [ ] Search upstream's issues, pull requests, discussions and roadmap first. The [filing guide](filing-guide.md) says what to look for.
- [ ] Start the branch from `upstream-mirror` and commit one logical change:

  ```bash
  git switch -c fix/thing upstream-mirror
  # edit, 'git add' new files, then
  git commit -am "Describe the change"
  ```

- [ ] Take it into `develop`. Cherry-pick it and do not merge the branch, or `develop` gets commits that a later rebase of the patch duplicates:

  ```bash
  git switch develop
  git cherry-pick upstream-mirror..fix/thing
  ```

- [ ] Write both drafts while the reasons are fresh. The file name is the branch name with `/` replaced by `-`. Commit them on `integration`, like everything in `docs/fork/`:

  ```bash
  git switch integration
  cp docs/fork/upstream/issue-drafts/example-issue-draft.md docs/fork/upstream/issue-drafts/fix-thing.md
  cp docs/fork/upstream/pr-drafts/example-pr-draft.md docs/fork/upstream/pr-drafts/fix-thing.md
  # fill in both, then
  git add docs/fork
  git commit -m "Draft the report for fix/thing"
  git switch develop
  git merge --no-edit integration
  ```

- [ ] Run the last check. It tests upstream plus this patch alone. Then [file the issue and the pull request](filing-guide.md#file-it) yourself:

  ```bash
  python3 tooling/workbench.py check --ready fix/thing
  ```

Keep the branch. It is the source of the patch until upstream has it.

### A patch that builds on another

Start it from that patch, and take only its own commits into `develop`:

```bash
git switch -c fix/second fix/first
# edit, 'git add' new files, then
git commit -am "Describe the change"
git switch develop
git cherry-pick fix/first..fix/second
```

`check` counts the commits of both for `fix/second`. Keep both branches: upstream gets `fix/first` first. To bring them up to date with upstream, rebase the last one, which moves the others along:

```bash
git rebase --update-refs upstream-mirror fix/second
git switch develop
```

### Two patches that fail only together

Each one passes alone, and `build` fails with both. Base the later one on the other, and put the repair there:

```bash
git rebase fix/first fix/second
# edit, 'git add' new files, then
git commit -am "Describe the repair"
git switch develop
git cherry-pick fix/second
```

From then on, `fix/second` is [a patch that builds on another](#a-patch-that-builds-on-another).

### Write patches that seldom conflict

A conflict needs two changes to the same lines, or to lines next to each other. So keep the part of a patch that lies in upstream's lines small:

- Put new code into a file of its own, and call it from upstream's file in one line.
- Insert lines instead of rewriting the ones that are there.
- Stay away from the places that everybody edits: the end of a list, the import block, the changelog. The middle of a list is safer.
- Do not reformat, rename or move anything that the change does not need.
- Fix one thing per patch. If upstream solves one of two problems, a patch that holds both has to be taken apart.

`git diff --stat upstream-mirror...fix/thing` shows how much of upstream a patch touches. To see how often upstream changes a file: `git log --oneline --since="1 year ago" upstream-mirror -- <file>`.

None of this is a reason to write worse code for upstream. If a patch is meant to be accepted there, the change belongs where upstream would have made it.

## Do fork-only work

Start the branch from `integration`, NEVER from `develop`. A sync keeps the version of protected files that is on `integration`, and a commit made on `develop` alone is lost in the next rebuild:

```bash
git switch -c fork/thing integration
# edit, 'git add' new files, then
git commit -am "Describe the change"
git switch integration
git merge --no-edit fork/thing
git switch develop
git merge --no-edit integration
```

Record a deliberate difference in [changes-from-upstream.md](changes-from-upstream.md).

### Move work out of develop

For a change that was made on `develop` itself, so that no patch branch and not `integration` has it. Do not merge `develop` anywhere. Look at what it is:

```bash
git diff integration...develop -- <files>
```

What upstream could want becomes a patch. `develop` has it already, so there is nothing to cherry-pick:

```bash
git switch -c fix/thing upstream-mirror
git diff --binary --no-renames integration...develop -- <files> | git apply --3way --index
git commit -m "Describe the change" -- <files>
```

What only the fork wants goes to `integration`:

```bash
git switch integration
git diff --binary --no-renames integration...develop -- <files> | git apply --3way --index
git commit -m "Describe the change" -- <files>
git switch develop
git merge --no-edit integration
```

The three dots leave out what `integration` got since `develop` last took it in. If one file has both kinds of change, or lines of another patch, edit it and take out what does not belong before `git commit`. `git diff HEAD -- <files>` shows what will be committed. A renamed file needs both names in `<files>`.

## Bring in changes you already have

`init` leaves your own commits where they were. Nothing builds or tests them until they are in a branch of the workbench.

**On a branch of its own, started from upstream:** `git log --oneline upstream-mirror..origin/<branch>` lists only commits of this change. Give the branch a name that `build` looks at, and take it into `develop`:

```bash
git branch --no-track fix/thing origin/<branch>
git switch develop
git cherry-pick upstream-mirror..fix/thing
```

**A branch that builds on another branch of yours:** the list also shows the commits of the other one. Bring that one in first, as above. Then take only the rest, or the first change comes into `develop` twice:

```bash
git branch --no-track fix/second origin/<second branch>
git switch develop
git cherry-pick fix/thing..fix/second
```

**On `main`, all together.** List them:

```bash
git log --oneline --no-merges upstream-mirror..main
```

Sort each one by the table above. For a patch, start a branch and copy its commits there. If they do not apply, [resolve the conflict](runbook.md#resolve-a-conflict):

```bash
git switch -c fix/thing upstream-mirror
git cherry-pick <commit>
git switch develop
git cherry-pick upstream-mirror..fix/thing
```

For fork-only work, do the same with a branch `fork/thing` from `integration`, and merge it as above. When all are placed, look at `git diff develop main`. Added lines there that are yours are still missing from `develop`.

## Take new upstream commits

```bash
git switch develop
python3 tooling/workbench.py sync
git merge --no-edit integration
python3 tooling/workbench.py check
```

This publishes nothing. To publish the result, use `sync --push` instead of `sync`, and finish with `git push origin develop`.

NEVER use `git merge upstream/main` (or `upstream/master`) or `git pull upstream` instead. That skips the gates and the protection of the fork's own files, and `release` refuses the result.

`sync` prepares the merge in a folder of its own under `~/.cache/fork-workbench/`, a Git worktree, and runs the gates there. It moves `integration` only when all blocking gates pass, and then tags it `LKG-<date>-<time>` in UTC.

If it stops at a conflict or a failed gate, the output has the steps: repair and commit in the folder that it names, come back, and then:

```bash
python3 tooling/workbench.py sync --continue    # runs the gates and moves integration
python3 tooling/workbench.py sync --abort       # or drops the attempt
```

The output names the upstream commits behind a conflict; read them with `git show <commit>` before you decide. When a plain `git merge` stops, `git log --merge --oneline --left-right` lists the commits of both sides.

If `git merge --no-edit integration` stops with `CONFLICT`, upstream changed the same lines as one of your patches. [Resolve it](runbook.md#resolve-a-conflict), and then bring the patch branch up to date too, see [Keep patches applicable](#keep-patches-applicable).

| Option | Use |
|---|---|
| `--to REF` | Stop at an upstream tag, branch or commit, for example the last one before a regression |
| `--skip GATE` | Leave out a gate. The result gets no LKG tag |
| `--checked TREE` | With `--to`, both as full hashes: do not run the gates, but require that the merge gives this Git tree. For the scheduled workflow |
| `--no-compare` | Do not rerun a failing gate on plain upstream |
| `--allow-deletions` | Accept a merge that deletes more files than the settings allow |
| `--allow-rewrite` | Accept that upstream rewrote its history, or drop commits that someone made on `upstream-mirror` |

## Undo a sync

Find the merge of the update in the list, and revert it. This also works once `develop` has it, or after it was published:

```bash
git log --oneline --first-parent --merges --grep="^Merge upstream" integration
git switch integration
git revert --no-edit -m 1 <merge>
git switch develop
git merge --no-edit integration
python3 tooling/workbench.py gates develop
```

If only one commit of upstream is unwanted, revert that one: `git revert --no-edit <commit>`, without `-m 1`. If a command stops with `CONFLICT`, [resolve it](runbook.md#resolve-a-conflict).

Record the difference in [changes-from-upstream.md](changes-from-upstream.md). Later syncs bring what is new after that, and leave the reverted part out. To take it back in, revert the revert:

```bash
git switch integration
git revert --no-edit <revert>
git switch develop
git merge --no-edit integration
```

When the sync has only just finished, and `integration` is neither merged into `develop` nor published, it can also be removed without a trace:

```bash
python3 tooling/workbench.py rollback            # undo the newest sync
python3 tooling/workbench.py rollback --list
python3 tooling/workbench.py rollback --tag LKG-20260803-203600
```

It asks before it removes anything. Where nobody can answer, such as in a script, read what it would remove and repeat it with `--yes`.

`integration` returns to the nearest LKG tag from before that sync. Your own commits since then are removed too, and the output has the command that brings them back. The next sync merges the same upstream commits again. Add a gate that catches the problem before that, or use `--to`.

## Keep patches applicable

`check` fetches upstream and tests every patch branch against it. It exits with status 1 if one needs work. Add `--write` to update the table in [pr-status.md](upstream/pr-status.md), with `integration` checked out, or name branches to test only those. `--json` prints the result for a program.

| Finding | What to do |
|---|---|
| `conflicts` | Run `sync` first, then `git rebase upstream-mirror fix/thing`, and [resolve the conflict](runbook.md#resolve-a-conflict). `git diff upstream-mirror fix/thing` MUST show this change and nothing else. Then `git switch develop` |
| `no issue draft ...`, `no PR draft ...` | Only with `--ready`. Write the file named, or rename yours to that |
| `PR draft has no ... section`, `PR draft section ... is empty`, `PR draft still has template placeholders` | Only with `--ready`. Complete the draft. `pr_sections` in the [settings](#settings) lists the sections it needs |
| `PR draft has no issue number` | Only with `--ready`. File the issue first, then put its number into the draft |
| `gate ... fails on upstream plus this branch` | Only with `--ready`. The patch is broken, or it needs another change of the fork. Repair and commit on `fix/thing`, or [base it on the patch that it needs](#a-patch-that-builds-on-another). Then `git switch develop`, and run `check --ready fix/thing` again |
| `landed` | Read the note. If it says that the branch can go, delete it and its drafts |
| `upstream took it and then reverted it` | Read upstream's reason for the revert before you file it again |
| `N of M commits already upstream` | `git rebase upstream-mirror fix/thing` drops them |
| `contains merge commits` | NEVER merge anything into a patch. If upstream was merged in, the same rebase puts it right. If it was another patch, `git rebase --onto upstream-mirror fix/other fix/thing` keeps only the commits of `fix/thing` |
| `contains conflict markers` | A line such as `<<<<<<<` was committed. Settle that place, and commit |
| `has no commits of its own` | Nothing was committed on this branch. Commit there, or delete it |
| `shares no history with upstream` | The branch comes from another project. Start a new one from `upstream-mirror`, and copy the change over |
| `contains commits of fork history` | It was started from the wrong branch, or rebased onto it. `status` prints the commands that move its own commits back |
| `is in integration too` | Someone merged `develop` or the patch into `integration`, so no rebuild can leave the patch out. [Take it out](#take-a-patch-out-of-integration) |
| `merged it and took it out again` | Run the command that the note gives, then `git switch develop` |
| `more than N commits` | Split the patch, or squash it |
| `changes protected files` | Take that part out; it is fork-only work |
| `contains forbidden text` | Remove the user name, path or other pattern named, from the commit message as well |

After rebasing a patch, `develop` still has the old version of it. `build` shows such differences. If the branch is on GitHub, a rebased branch needs `git push --force-with-lease origin fix/thing`.

### Take a patch out of integration

Find its commits in `integration`, revert them there, and renew the patch. Without the renewal, Git considers the patch merged and never adds it again:

```bash
git log --oneline --no-merges upstream-mirror..integration
git switch integration
git revert --no-edit <commit>
git rebase --force-rebase upstream-mirror fix/thing
git switch develop
git merge --no-edit integration
python3 tooling/workbench.py check fix/thing
```

If the column "In develop" says `no`, the revert has reached `develop` too. Give it the patch again:

```bash
git cherry-pick upstream-mirror..fix/thing
```

## Remove a patch from the fork

For a change that you no longer want, or that upstream has solved another way. Undo it in `develop`, and rename its branch so that `build` and `check` skip it but you still have it:

```bash
git switch develop
git log --oneline --no-merges integration..develop
git revert --no-edit <each commit of the patch, newest first>
git branch -m fix/thing dropped/fix/thing
python3 tooling/workbench.py build
```

`build` should say that `develop` has the same content. The next release will not have the patch. If the branch is on GitHub too, delete it there, or `build` finds it again: `git push origin --delete fix/thing`.

If the change is not a patch but was made on `integration`, revert it there, and merge `integration` into `develop`.

## Rebuild from the patches

```bash
python3 tooling/workbench.py build
```

This starts from `integration`, merges the patch branches one at a time, runs the gates, and moves `candidate` to the result. It refuses to replace a `candidate` that has commits of yours. It never changes `develop`, but reports how `develop` differs. A difference is work that is in no patch branch, or a patch that is outdated on one side.

`has nothing to add` means that `integration` or an earlier patch has this change already. A patch that conflicts is left out, and the output names the patches it conflicts with. There are three ways to deal with that:

- Put them in a working order with `order` in the settings.
- Base one patch on the other, if it needs it anyway.
- Resolve the conflict once. This is the way if the patch conflicts with `integration`: the patch stays as upstream needs it. `build --resolve` stops at the first conflict. Commit the resolution in the folder it names, and run `build` again. Only the conflict resolution is taken over; any other change belongs in a patch branch. Git records resolutions and reuses them (`git help rerere`), in this clone only. Recording stays switched on for the whole clone after the first use.

When the build is complete, you can replace `develop` with it. This drops everything that only `develop` has. So first look at each file in `git diff candidate develop`, and move what you need to a patch branch or to `integration`. Then replace the content of `develop` with that of `candidate`. The first line keeps a way back:

```bash
git branch develop-before-rebuild develop
git switch develop
git reset --keep "$(git commit-tree 'candidate^{tree}' -p develop -p candidate -m 'Rebuild develop')"
```

The last command makes one commit on top of `develop` that has exactly the files of `candidate`. The history stays, so no push has to be forced, and a patch that the build left out is gone from the next release.

From then on, change patches in their branches, and rebuild instead of cherry-picking.

## Release

```bash
python3 tooling/workbench.py build
python3 tooling/workbench.py release --tag v1.4
```

This publishes nothing. To publish the release, add `--push`.

`build` should say that `develop` has the same content. `release` merges `develop` into `main`, runs the gates on the result, and tags it. Without `--tag`, the tag is today's date in UTC, such as `v2026.08.03`. No gate can be skipped. A conflict or a failed gate is repaired as in a sync, with `release --continue` or `release --abort`.

**No `main`?** Upstream's default branch has another name. Create `main` once, or set `release` in `[branches]` to the name you want:

```bash
git branch main upstream-mirror
```

### Hotfix

A fix that the users of a release need now goes straight to `main`, without the other work waiting in `develop`:

```bash
git switch -c hotfix/thing main
# edit, 'git add' new files, then
git commit -am "Describe the change"
python3 tooling/workbench.py gates hotfix/thing
git switch main
git merge --no-edit hotfix/thing
git tag v1.4.1
```

To publish it: `git push --atomic origin main v1.4.1`.

Then make it a patch, which also brings it into `develop`. Until then, `status` warns that `main` has work that `develop` does not have:

```bash
git switch -c fix/thing upstream-mirror
git cherry-pick v1.4..hotfix/thing    # v1.4 is the release that the hotfix started from
git switch develop
git cherry-pick upstream-mirror..fix/thing
```

If a `git cherry-pick` stops with `CONFLICT`, the code has changed since that release. [Resolve it](runbook.md#resolve-a-conflict).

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
  run = "! git grep -nIiE 'github[.]com/OWNER/PROJECT/(issues|discussions|security)|project[.]example' -- ':!LICENSE' ':!NOTICE' ':!CHANGELOG.md' ':!docs/fork' ':!workbench.toml'"
  fork_only = true
  ```

  Put upstream's repository and domains there. Name only the pages that you replace: in Go, for example, the address of the repository alone is also the import path. Exclude files where the address belongs, such as credits.

Before you send a report on to upstream, reproduce it on `upstream-mirror`.

### Step 2: use a name of your own

- [ ] Read upstream's license and trademark rules. Keep its copyright and license notices; a new name does not remove them.
- [ ] Change what users see and install: program name, package name, icon, and the directories for settings and data. The last two keep both programs apart on one computer.
- [ ] Leave internal names as they are. Each renamed line conflicts whenever upstream changes it, and nobody reports a bug because of the name of a function.
- [ ] If you do rename a directory, use `git mv` in a commit of its own. Upstream's changes, and files that it adds, then follow to the new place.
- [ ] Add files that you replaced completely to the list `protected` in `workbench.toml`, for example the line `"README.md",`. A sync then leaves them alone.
- [ ] If the old name must not appear at all, add a gate for it:

  ```toml
  [[gate]]
  name = "old-name"
  run = "! git grep -nIi 'oldname' -- ':!LICENSE' ':!NOTICE' ':!docs/fork' ':!workbench.toml'"
  fork_only = true
  ```

When one of these gates fails after a sync, its output shows the lines. Do the steps at the end of the output.

Patches stay in upstream's form, so they can still be sent there. `patches.branches`, `ignore` and `order` select which of them `build` puts into your version.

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

## Command line

`python3 tooling/workbench.py <command> --help` prints what each command takes. An option that takes no value is off unless you add it, so `sync` and `release` publish nothing until you pass `--push`.

| Command | Option | Default | Meaning |
|---|---|---|---|
| any | `--version` | | Print the version, and stop |
| `init` | `--upstream URL` | none | The project that was forked, for a clone that has no remote for it yet |
| `init` | `--remote NAME` | `upstream` | The remote that `init` creates, or uses if it is already there |
| `init` | `--branch NAME` | upstream's default branch | The upstream branch to follow. It becomes `upstream_branch` |
| `gates` | `REVISION` | `HEAD`, the commit you are on | The commit to test, on a clean checkout of it |
| `gates` | `--skip NAME` | no gate is left out | Leave out a gate. Repeat the option for more than one |
| `sync` | `--continue`, `--abort` | neither | Finish a merge that stopped at a conflict, or drop it |
| `sync` | `--push` | off | Push `integration` and its new LKG tag, then `upstream-mirror`, to the origin remote |
| `sync` | `--checked TREE` | none | With `--to`: do not run the gates, but require that the merge gives this tree |
| `sync` | `--skip NAME` | no gate is left out | Leave out a gate. Repeat the option for more than one |
| `sync` | `--to REF` | the newest upstream commit | Merge no further than this upstream tag, branch or commit |
| `sync` | `--allow-deletions` | off | Accept a merge that deletes more files than `max_deleted_files` or `max_deleted_percent` allows |
| `sync` | `--allow-rewrite` | off | Accept upstream history that was rewritten |
| `sync` | `--no-compare` | off, so a failing gate is rerun on plain upstream | Do not run that second test |
| `check` | `BRANCH` | every patch branch | Check only the branches named |
| `check` | `--ready`, `--json` | neither | Also require complete drafts and passing gates, or print JSON for a program |
| `check` | `--write` | off | Update the generated table in `pr-status.md` |
| `build` | `--resolve`, `--abort` | neither | Stop at the first conflict so that it can be resolved, or drop that build |
| `build` | `--skip NAME` | no gate is left out | Leave out a gate. Repeat the option for more than one |
| `build` | `--no-compare` | off | Do not search for the patch that breaks a gate |
| `release` | `--continue`, `--abort` | neither | Finish a merge that stopped at a conflict, or drop it |
| `release` | `--push` | off | Push the release branch and the tag to the origin remote |
| `release` | `--tag NAME` | `vYYYY.MM.DD`, today in UTC | The name of the release tag |
| `rollback` | `--tag NAME` | the newest LKG tag before the current commit | The tag to return `integration` to |
| `rollback` | `--list` | off | List the LKG tags, and change nothing |
| `rollback` | `--yes` | off, so it asks first | Do not ask for confirmation |

## Settings

`workbench.toml` is read from the checkout the command runs in. A misspelled setting is an error. A complete file, in which every line but the gates may be left out:

```toml
upstream_remote = "upstream"
upstream_branch = "main"
origin_remote = "origin"
protected = ["README.md", "workbench.toml", "tooling/workbench.py", ".github/workflows/sync-upstream.yml", "docs/fork/"]
max_deleted_files = 100
max_deleted_percent = 50

[branches]
release = "main"

[patches]
branches = ["fix/*", "feat/*"]
ignore = ["fix/experiment-*"]
order = ["fix/first"]
max_commits = 3
forbidden = ["/home/[A-Za-z0-9._-]+/"]

[[gate]]
name = "test"
run = "python3 -P -m unittest"
timeout = 600

[[gate]]
name = "lint"
run = "ruff check ."
blocking = false

[[gate]]
name = "contacts"
run = "! git grep -nIi 'github[.]com/OWNER/PROJECT/issues' -- ':!docs/fork' ':!workbench.toml'"
fork_only = true
```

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

## Write good gates

- Verify the lockfile first, with a command that cannot change it: `npm ci`, `pnpm install --frozen-lockfile`, `uv lock --check`, `cargo check --locked`.
- Use the linter and the test runner upstream uses. If upstream does not pass its own linter, set `blocking = false` rather than removing the gate.
- The checkout is new each time, so a gate has to install what it needs. The package managers' own caches keep this fast. `$WORKBENCH_ROOT` is the checkout the command was started from, for example for a virtual environment: `"$WORKBENCH_ROOT/.venv/bin/python" -P -m pytest`. The `-P` keeps Python from importing a file that upstream put in the checkout (or one that the gate wrote there), under a name of a module that the command imports. A gate that upstream can add files to MUST write it in every Python command.
- See a new gate fail once. Break what it checks, commit, run `gates`, and take the commit back with `git reset --keep HEAD~1`. A test command can pass without testing anything: `make check` does in a folder that has no tests. A gate that passes in 0.0 seconds is suspect.
- In `a | b` the shell reports only the result of `b`. Do not pipe a test run into another command.
- `CI=true` is set unless the environment already has a value.

## Adopt the workbench in a fork that has these branches

- [ ] Run `init` in a clone, as the README of Fork Workbench shows. It finds `upstream-mirror` and `integration`, and puts its files on the new branch `fork/workbench`. It replaces an older `sync-upstream.yml` there, brings along your files in `docs/fork/`, even those that only `develop` had, and changes no other branch.
- [ ] On `fork/workbench`, remove the scripts that this replaces, for example `git rm -r tooling/sync-upstreams`.
- [ ] Copy the old list of protected files and the old gates to `workbench.toml`.
- [ ] Run `python3 tooling/workbench.py gates`. It MUST pass.
- [ ] Merge `fork/workbench` into `integration`, and `integration` into `develop`.
- [ ] Run `python3 tooling/workbench.py check`. Expect findings if patches were not tested against upstream before.

## Update the workbench

`python3 tooling/workbench.py --version` names the version in the fork. Get the new one, and read what has changed. A release says in its notes what breaks:

```bash
git -C ../fork-workbench pull --ff-only
git -C ../fork-workbench log --oneline -20
```

Then copy the script and its pages. Your drafts, `pr-status.md` and `changes-from-upstream.md` stay as they are:

```bash
git switch integration
cp ../fork-workbench/tooling/workbench.py tooling/
cp ../fork-workbench/docs/fork/{README,guide,runbook,walkthrough,filing-guide}.md docs/fork/
git add tooling/workbench.py docs/fork
git commit -m "Update the workbench"
python3 tooling/workbench.py gates
git switch develop
git merge --no-edit integration
```

The scheduled workflow has your own steps for the toolchain. Compare it, and carry over by hand what is new:

```bash
git diff --no-index .github/workflows/sync-upstream.yml ../fork-workbench/.github/workflows/sync-upstream.yml
```
