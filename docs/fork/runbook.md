# Runbook

Every message of `python3 tooling/workbench.py` that starts with `error:` or `warning:`, and what to do about it. Search this page for a few words from the message. `...` stands for a name or number that differs.

1. Read the last lines of the output. If they are numbered steps, do them as they are.
2. If not, find the message below.
3. If it starts with `git ... failed`, Git itself refused. Its own words follow, and [Git refused](#git-refused) has the common ones.

A command that stopped has exit status 1. It has not moved `integration`, `develop` or `main`, unless the table says so. While a merge waits for you, it is in a folder of its own, the **waiting folder**, which the output names. In the tables, `sync` is short for `python3 tooling/workbench.py sync`, and the same for the other commands.

## Before anything ran

| Message | Do this |
|---|---|
| `workbench.toml not found`, or Python `can't open file ... tooling/workbench.py` | You are on a branch without the workbench, such as a patch branch: `git switch develop` |
| `is not inside a Git working tree` | Go to the folder of your clone |
| `this clone is shallow` | `git fetch --unshallow` |
| `no gates are configured` | Add the commands that build and test the project: [Write good gates](guide.md#write-good-gates) |
| `skip names no configured gate` | Use a `name` from a `[[gate]]` in `workbench.toml` |
| `is not a commit` | The name after `gates` is no branch, tag or commit of this clone. `git branch --all` lists the branches |
| `branch ... does not exist here or on origin` | For `main`: [Release](guide.md#release). For another branch: `git fetch origin`, or the fork is [not set up](walkthrough.md#2-set-up-the-branches) |
| `remote ... does not exist` | `git remote add upstream <address of the original project>` |
| `another sync is running in this repository` | Also for `build` and `release`. Wait for the other run, or stop it. After a crash there is nothing to clean up. |
| `is already waiting in` | An earlier attempt was not finished. Use `--continue` or `--abort`. |
| `is in progress`, after `no sync` | There is nothing to continue. Run the command without `--continue` |
| `that this clone lacks` | Someone else, or the scheduled sync, has published first. Run `git fetch origin`, then update your branch. |

## A sync, build or release stopped

| Message | Do this |
|---|---|
| `N files in conflict` | Do the numbered steps. [Resolve a conflict](#resolve-a-conflict) says how to edit the files |
| `gate ... failed` | Do the numbered steps. The `RESULT` line above them says whose failure it is, see the next four rows |
| `RESULT: ... also fails on unmodified upstream` | First rule out this machine: a missing package or tool fails on both sides too. Compare the two outputs, as a failure of the fork can hide among the others. If upstream is the cause, report it there. To go on meanwhile, commit a small fix in the waiting folder and use `--continue`, or `--abort` and use `sync --to <last good commit>`. |
| `RESULT: ... in the fork's own changes` | An upstream change broke the fork's code. Fix it in the waiting folder and use `--continue`. |
| `RESULT: upstream alone already fails at ...` | That gate is wrong for this project, or a tool is missing. Correct it first, see "The gate itself is wrong" below |
| `checks what only the fork has` | The update brought back something that a gate of the fork rejects, such as upstream's name or address. Change the lines shown above the message in the waiting folder, commit, and use `--continue`. |
| The gate itself is wrong | `sync --abort`, correct `workbench.toml` on `integration`, commit, and start again. A repair in the waiting folder does not change the gates |
| `candidate was not touched` | A build failed. The `RESULT` line names the patch that causes it. Repair it in its own branch, and build again. If the patch passes alone, see [Two patches that fail only together](guide.md#two-patches-that-fail-only-together) |
| `RESULT: integration fails without any patch` | No patch is to blame: the code on `integration` is broken. Repair the code, not the gate, on a branch from `integration`, as [fork-only work](guide.md#do-fork-only-work). `python3 tooling/workbench.py gates integration` MUST pass before you build again |
| `conflicts in ... Resolve and commit in` | From `build --resolve`. Resolve and commit in the folder named, then run `build` again |
| `the build is incomplete, these patches were left out` | `candidate` was made without them. The line `LEFT OUT` above says why. For a conflict, do the numbered steps. NEVER rebase the patch onto `integration` instead. Other ways: [Rebuild from the patches](guide.md#rebuild-from-the-patches) |
| `contains commits of the fork, so upstream cannot take it` | The patch branch was started from `integration` or `develop`, or one of them was merged into it. Do the numbered steps: they copy its own commits to a new start, and move the branch there. If the message asks which commits belong to it, look at each with `git show <commit>`, and put the right ones into step 1 |
| `changed tracked files` | The gate edits files, usually a lockfile. Use a command that only verifies. |
| `made or checked out another commit` | The gate ran `git commit` or `git checkout`. Remove that from the command. |
| `no result within N s` | The gate hung, or needs a higher `timeout`. |
| `develop has taken commits of upstream without sync` | Somebody ran `git merge` or `git pull` with an upstream branch. Do the numbered steps. If the merge had changed files of the fork, the first step puts them back |
| `this merge deletes N of M files` | Look at the waiting folder. Continue with `--continue --allow-deletions`, or drop it with `--abort`. |
| `rewrote its history` | Compare with `git log --oneline --left-right upstream-mirror...upstream/main`, or `upstream/master` if that is its branch. If the commits marked `<` are yours, someone committed to the mirror: move them to a patch branch. Otherwise ask upstream why, then use `--allow-rewrite`. |
| `has commits that 'build' did not make` | Someone worked on `candidate`. Rename that branch, move the commits to patch branches, and build again. |
| `this merge changes protected files` | If the repair did not need that, restore them before you publish: on `integration`, `git checkout integration@{1} -- <file>`, then commit. |
| `has uncommitted work` | Commit in the folder named. A hook of upstream that cannot run there can be skipped with `git commit --no-verify`; the gates still run. |
| `is no longer on ...`, or `is not on ...; check that branch out there` | Somebody switched branches in the waiting folder. Go there and run `git switch workbench/sync`, or `workbench/release`. If commits were made on the other branch, `git merge --no-edit <that branch>` |
| `does not hold a merge` | The merge in the waiting folder was undone. Use `--abort` and start again |
| `got another commit while the gates ran` | The new commit was not tested. Use `--continue`, which tests it |
| `has moved since` | The branch got new commits during the repair. Use `--abort` and start again. Git reuses the conflict resolutions it recorded. |
| `moved while this command was running` | Somebody else, or another window, changed the branch. Run the command again |
| `is checked out in ... with changes that this would overwrite` | Commit, stash or move the changes in that checkout. Ignored files count too. If the message came at the end of a sync, `sync --continue` goes on from there. |
| `is checked out in ..., which is missing` | If you deleted that folder, `git worktree prune`. If it is on a disk that is not connected, connect it |
| `upstream has no branch, tag or commit` | The name after `--to` has to exist upstream. `git ls-remote upstream` lists the names |
| `is not part of upstream/...` | Only with `--checked`: the commit is not in upstream's branch. Treat it as hostile until you know where it came from |
| `this merge gives ..., but the gates checked ...` | See [The scheduled sync is failing](#the-scheduled-sync-is-failing) |

## A warning after a command that succeeded

Do the numbered steps as they are, one after the other. Replace `<name>` with a name, and `<what it does>` with a commit message. Then run `python3 tooling/workbench.py status` again, until it prints no `warning:`. It shows one repair at a time, because each one changes the next.

| Message | Do this |
|---|---|
| `changed on develop, and not committed` | Files were edited on a branch where nobody should edit. The steps take the edits to a new branch and commit them there. If the message says `do not fit on`, they build on what only `develop` has: commit them, and `status` then says where they belong |
| `on upstream-mirror is not of upstream` | Somebody committed to `upstream-mirror`, which has to be exactly what upstream has. The step gives the commits a patch branch and puts the mirror back |
| `cannot tell whether careless work was left behind` | The command itself has done its work. The rest of the message says what Git could not read, such as a branch without a common history with upstream |
| `is behind origin/integration` | Somebody has published newer work. The step takes it over. Without it, their work would look like changes that belong nowhere |
| `has stopped in this checkout` | A `git merge`, `cherry-pick`, `revert` or `rebase` met a conflict, and nobody has finished it. Finish it, or drop it with the command shown. A merge `with commits of upstream` is always dropped: use `sync` for that |
| `the code of a commit twice` | A change is in `develop` or `integration` already, and a merge adds it again without a conflict. Git does this when the change looks like the code beside it and that code has changed since. Run the steps shown; they take one copy out. NEVER move the second copy into a patch branch |
| `builds on an older version of` | Someone rebased or changed the first of two patches, and the second still has the old version of it. Run the command shown. To avoid it, see [A patch that builds on another](guide.md#a-patch-that-builds-on-another) |
| `have different versions of the same commit` | Two patch branches have the same commit with different content, and this clone does not know whether one replaces the other. Read the comparison first. The last command drops the version of the first branch, so save what is still needed |
| `changed the same lines in` | `develop` and `integration` have different text in the same place. Merge `integration` into `develop`, and keep what both want. Until then a rebuild would take the text of `integration` alone |
| `reverted a merge of develop or of a patch` | Somebody merged the wrong branch into `integration` and undid that with `git revert`. The next merge of `integration` would undo the same work in `develop`. The steps let `develop` keep it |
| `has work that develop does not have` | A [hotfix](guide.md#hotfix) is on `main` alone, so the bug is still in `develop`. The steps make it a patch and give it to `develop` |
| `is in integration too` | Somebody merged `develop` or a patch into `integration`. Do the numbered steps. `develop` keeps the patch. For more: [Take a patch out of integration](guide.md#take-a-patch-out-of-integration) |
| `merged ... and took it out again` | Git considers this patch merged, so no build adds it. Do the numbered step, which renews its commits. If the branch is on GitHub: `git push --force-with-lease origin fix/thing` |
| `the fork lost its own text in` | A conflict was settled with upstream's text alone. The message shows the lines that the fork had there. Put back what is still wanted, as [fork-only work](guide.md#do-fork-only-work), before you release |
| `in no patch branch and not on integration` | Somebody made a change on `develop` itself. Nothing is lost yet. Do the numbered steps. If a file holds more than one change, or the message says `By hand`, see [Move work out of develop](guide.md#move-work-out-of-develop) |
| `integration has taken commits of upstream without sync` | Somebody ran `git merge` or `git pull` with an upstream branch on `integration`. Do the numbered steps, `git tag` only if the gates pass. If the merge had changed files of the fork, the first step puts them back |
| `no LKG tag was made` | A gate was skipped, so `rollback` cannot return to this state. Run `gates integration`. If it passes, tag the state: `git tag LKG-<name> integration` |
| `was NOT pushed` | `integration` is published and `upstream-mirror` is not. [A push failed](#a-push-failed) |
| `could not delete all of` | Delete the folder named. A gate has left files there that you may not change; `chmod -R u+w <folder>` helps |

## Checks, releases and rollback

What `check` writes in the column Notes is explained in [Keep patches applicable](guide.md#keep-patches-applicable).

| Message | Do this |
|---|---|
| `not a patch branch` | The name does not match `branches` under `[patches]` in `workbench.toml`, for example `fix/*`. Rename the branch, or add a pattern |
| `every gate is fork_only` | `check --ready` needs a gate that upstream's own code can pass, such as its tests |
| `needs these two lines around the generated table` | Put the two lines shown back into `pr-status.md`, one below the other |
| `tag ... already exists; choose another one` | Name a new tag: `release --tag v1.4.1` |
| `and it was not pushed, because there was nothing to merge` | The release was made before, without `--push`. Push it with the command shown |
| `there is no tag`, `is not in the history of` | `rollback --list` shows the tags that a rollback can go to |
| `develop has this update already` | `rollback` is only for an update that has gone nowhere yet. Do the numbered steps, see [Undo a sync](guide.md#undo-a-sync) |
| `no LKG tag is older` | This would undo the first sync. The message has the commands |
| `add --yes to confirm` | A rollback asks for confirmation, which needs a terminal. Read what it is about to remove, then repeat it with `--yes` |

## Settings in workbench.toml

| Message | Do this |
|---|---|
| `has an unknown setting` | A misspelling. The message lists the names that exist |
| `must be a non-empty ...`, `must be a table` | The value has the wrong type. [Settings](guide.md#settings) has an example of each |
| `write each gate as a [[gate]] section` | Two pairs of brackets, and `gate`, not `gates` |
| `checks nothing, so` | The gate runs `true`, `echo` or the like. Without the project's tests, use the command that builds it. If that fails too, find out why first: [Write good gates](guide.md#write-good-gates) |
| `two gates have the same name`, `two entries of [branches] name the same branch` | Give each its own name |
| `is no plain name` | The commands that the script prints contain this name, and a shell would read more into it. Rename the branch or remote |
| `[patches]: forbidden pattern` | The regular expression is not valid. The message says where |
| `protected path ... must be a file or directory in the repository` | Write it from the top of the repository, without `/` in front and without `..` |
| `[patches] order names no patch branch` | The branch is gone or renamed. Take it out of `order` |

## Setting up with init

| Message | Do this |
|---|---|
| `run this inside a clone of your fork`, `this is Fork Workbench itself` | Go to the clone of your fork, and call the script of Fork Workbench from there, as in the [walkthrough](walkthrough.md#2-set-up-the-branches) |
| `is not a complete copy of Fork Workbench` | Clone the whole repository again |
| `there is no remote ...; name the project you forked` | Add `--upstream <address of the original project>` |
| `remote ... already points to` | Leave `--upstream` out, or correct the address: `git remote set-url upstream <address>` |
| `cannot tell upstream's default branch` | Add `--branch <name>` |
| `upstream already has ..., which this would overwrite` | Upstream uses one of the workbench's file names. The workbench cannot be added next to it |
| `upstream has a symbolic link at` | Files would be written to where the link leads. The workbench cannot be added to this project |
| `git cannot create the branch ... beside` | Rename the branches named, with the command shown |
| `already set up` | Nothing to do. For a newer version: [Update the workbench](guide.md#update-the-workbench) |
| `only one of ... exists; create or rename the other first` | An earlier setup was not finished. If you have no work on the one that exists, delete it with `git branch -D <name>` and run `init` again |
| `exists already; merge or delete it first` | `fork/workbench` is left from an earlier `init`. Merge it into `integration`, or delete it |

## Git refused

| Message | Do this |
|---|---|
| `Could not resolve host`, `Could not read from remote repository`, `Authentication failed` | The network, the address or the login. `git fetch upstream` and `git fetch origin` show which |
| `CONFLICT`, `could not apply` | Both sides changed the same lines. [Resolve a conflict](#resolve-a-conflict) |
| `The previous cherry-pick is now empty` | The branch has this change already. `git cherry-pick --skip` |
| `[rejected]`, `non-fast-forward`, `fetch first` | On a patch branch that you rebased, this is expected: `git push --force-with-lease origin fix/thing`. On any other branch, somebody published before you: `git fetch origin`, `git merge --no-edit origin/<branch>`, and push again. NEVER force it there |
| `git merge ... failed`, `cannot merge`, `cannot compare` | If it says `unrelated histories`, the branch does not come from this project. Otherwise, a commit is missing: `git fetch --all` |
| `Please tell me who you are` | `git config --global user.name "<name>"` and `git config --global user.email "<address>"` |

## Resolve a conflict

Git stops when both sides changed the same lines, and leaves both versions in the file:

```text
<<<<<<< HEAD
the lines above the ======= are one side
=======
the lines below it are the other side
>>>>>>> 1a2b3c4
```

Which side is whose depends on what was running. In a rebase it is the other way round than in a sync:

| What stopped | Above `=======` | Below `=======` |
|---|---|---|
| `sync` | The fork, from `integration` | Upstream |
| `git merge --no-edit integration`, on `develop` | `develop`, with your patches | `integration`, with what is new upstream |
| `git rebase upstream-mirror fix/thing` | **Upstream** | **Your patch** |
| `git cherry-pick` | The branch you are on | The commit you are copying |
| `git revert` | The branch you are on | The text from before the commit you are undoing |

1. Go to the folder with the conflict. For `sync`, `build` and `release` it is the waiting folder, which the output names. Otherwise it is your clone.
2. List the files: `git status --short`. Those marked `UU`, `AA`, `DU` or `UD` have a conflict. With `DU` or `UD`, one side deleted the file: keep it with `git add <file>`, or delete it with `git rm <file>`.
3. Find out why the other side made its change. In a merge, `git log --merge --oneline --left-right` lists the commits, and `git show <commit>` has the reason for one.
4. Edit only the lines between the markers, until they do what both sides wanted, and delete the three marker lines. NEVER write the whole file anew: that loses changes in the rest of it which Git has merged already. NEVER keep one side only to get rid of the conflict.

   In a `sync`, keep what the fork changed on purpose, such as its name, and take in what is new upstream. NEVER put the code of a patch in there, even if you were asked to keep it. It is in `develop`, and meets the update in the next step.
5. Run `git diff --check`. It MUST NOT print `leftover conflict marker`.
6. Run `git add <file>` for each file, and finish what was running:

| What stopped | Finish it | Give up |
|---|---|---|
| `sync` | `git commit --no-edit`, go back to your clone, `python3 tooling/workbench.py sync --continue` | `python3 tooling/workbench.py sync --abort` |
| `release` | The same with `release --continue` | `python3 tooling/workbench.py release --abort` |
| `build --resolve` | `git commit --no-edit`, go back to your clone, `python3 tooling/workbench.py build` | `python3 tooling/workbench.py build --abort` |
| `git merge` | `git commit --no-edit` | `git merge --abort` |
| `git rebase` | `GIT_EDITOR=true git rebase --continue` | `git rebase --abort` |
| `git cherry-pick` | `GIT_EDITOR=true git cherry-pick --continue` | `git cherry-pick --abort` |
| `git revert` | `GIT_EDITOR=true git revert --continue` | `git revert --abort` |

`GIT_EDITOR=true` keeps Git from opening a text editor. A rebase or cherry-pick of several commits can stop again at the next one: do the same steps again.

After `sync --continue`, the update is on `integration` only. Take it into `develop`:

```bash
git switch develop
git merge --no-edit integration
```

Then look at the result. Tests do not notice a change that slipped in or got lost:

| After | Run | It MUST show |
|---|---|---|
| `sync` | `git diff upstream-mirror integration` | What makes the fork yours, such as its name and settings, and no code of a patch |
| `git merge --no-edit integration` | `git diff integration develop` | Your patches, and nothing else |
| `git rebase upstream-mirror fix/thing` | `git diff upstream-mirror fix/thing` | The change of this patch, and nothing else |

If it shows more, correct the file on that branch and commit.

## A push failed

The local result is complete, and only publishing it failed. Fix the cause and push by hand:

```bash
git push --atomic origin integration <LKG tag>
git push --force-with-lease origin upstream-mirror
```

`refusing to allow ... to create or update workflow` means that the token lacks the Workflows permission.

## The scheduled sync is failing

- [ ] Open the run linked from the issue and find the job that failed.
- [ ] `gates`: run `python3 tooling/workbench.py sync` in a clone, and go on with [A sync, build or release stopped](#a-sync-build-or-release-stopped). Publish with `sync --continue --push`.
- [ ] `publish`: the token has expired or lacks a permission, or `integration` moved during the run. In the last case the next run succeeds. If it says `this merge gives X, but the gates checked Y`, compare `workbench.toml` on `develop` and `integration` first: the jobs read one each. If they are the same, treat the new upstream commits as hostile until you know why.
- [ ] `patches`: upstream could not be fetched. Patches that need work do not fail this job.

The issue closes itself after the next run that succeeds.

If no runs appear at all, check that `UPSTREAM_URL` is set, that the default branch has the workflow file, and that GitHub has not disabled the workflow after 60 days without activity.

## The waiting folder is broken or gone

Everything under `~/.cache/fork-workbench/` can be deleted. Afterwards run `sync --abort`, `build --abort` or `release --abort` for the operation that `status` lists as waiting. A repair that was committed is kept in the branch `workbench/<operation>` until then, and `--continue` restores its folder.
