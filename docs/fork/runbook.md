# Runbook

What to do about each message of `python3 tooling/workbench.py`. Search this page for words from the message. In the tables, `sync --continue` is short for `python3 tooling/workbench.py sync --continue`.

Every failure ends with exit status 1, and leaves `integration`, `develop` and `main` where they were unless noted.

## A sync, build or release stopped

| Message | Do this |
|---|---|
| `N files in conflict` | Go to the worktree named. Resolve, `git add`, `git commit`. Then run the command with `--continue`. |
| `gate X failed` and `also fails on unmodified upstream` | First rule out this machine: a missing package or tool fails on both sides too. Compare the two outputs, as a failure of the fork can hide among the others. If upstream is the cause, report it there. To go on meanwhile, commit a small fix in the worktree and use `--continue`, or `--abort` and use `sync --to <last good commit>`. |
| `gate X failed` and `in the fork's own changes` | An upstream change broke the fork's code. Fix it in the worktree and use `--continue`. |
| `upstream alone already fails at Y` | Fix or relax gate Y first. |
| `checks what only the fork has` | The update brought back something that a gate of the fork rejects, such as upstream's name or address. Change the lines shown above the message in the worktree, commit, and use `--continue`. |
| `changed tracked files` | The gate edits files, usually a lockfile. Use a command that only verifies. |
| `made or checked out another commit` | The gate ran `git commit` or `git checkout`. Remove that from the command. |
| `has commits that 'build' did not make` | Someone worked on `candidate`. Rename that branch, move the commits to patch branches, and build again. |
| `this clone is shallow` | `git fetch --unshallow` |
| `workbench.toml not found`, or Python `can't open file ... tooling/workbench.py` | You are on a branch without the workbench, such as a patch branch. `git switch develop` |
| `branch 'main' does not exist` | [Release](guide.md#release) |
| `no result within N s` | The gate hung, or needs a higher `timeout`. |
| `this merge deletes N of M files` | Inspect the worktree. Continue with `--continue --allow-deletions`, or drop it with `--abort`. |
| `rewrote its history` | Compare with `git log --oneline --left-right upstream-mirror...upstream/main`. If the commits marked `<` are yours, someone committed to the mirror: move them to a patch branch. Otherwise ask upstream why, then use `--allow-rewrite`. |
| `already waiting` | An earlier attempt was not finished. Use `--continue` or `--abort`. |
| `another sync is running` | Also for `build` and `release`. Wait for the other run, or stop it. After a crash there is nothing to clean up. |
| `this merge changes protected files` | If the repair did not need that, restore them before you publish: on `integration`, `git checkout integration@{1} -- <file>`, then commit. |
| `has uncommitted work` | Commit in the worktree named. A hook of upstream that cannot run there can be skipped with `git commit --no-verify`; the gates still run. |
| `has moved since` | The branch got new commits during the repair. Use `--abort` and start again. Git reuses the conflict resolutions it recorded. |
| `is checked out in ... with changes that this would overwrite` | Commit, stash or move the changes in that checkout. Ignored files count too. If the message came at the end of a sync, `sync --continue` goes on from there. |
| `that this clone lacks` | Someone else, or the scheduled sync, has published first. Run `git fetch origin`, then update your branch. |

## A push failed

The local result is complete, and only publishing it failed. Fix the cause and push by hand:

```bash
git push --atomic origin integration <LKG tag>
git push --force-with-lease origin upstream-mirror
```

`refusing to allow ... to create or update workflow` means that the token lacks the Workflows permission.

## The scheduled sync is failing

- [ ] Open the run linked from the issue and find the job that failed.
- [ ] `gates`: run `python3 tooling/workbench.py sync` in a clone, and go on with the first table. Publish with `sync --continue --push`.
- [ ] `publish`: the token has expired or lacks a permission, or `integration` moved during the run. In the last case the next run succeeds. If it says `this merge gives X, but the gates checked Y`, compare `workbench.toml` on `develop` and `integration` first: the jobs read one each. If they are the same, treat the new upstream commits as hostile until you know why.
- [ ] `patches`: upstream could not be fetched. Patches that need work do not fail this job.

The issue closes itself after the next run that succeeds.

If no runs appear at all, check that `UPSTREAM_URL` is set, that the default branch has the workflow file, and that GitHub has not disabled the workflow after 60 days without activity.

## A bad sync was promoted

```bash
python3 tooling/workbench.py rollback
git push --force-with-lease origin integration
```

If it is already merged into `develop`, revert the merge there: `git revert -m 1 <merge commit>`. Revert that revert before merging `integration` again, or Git will treat the reverted commits as already merged.

Add a gate that detects the problem before the next sync.

## The worktree directory is broken or gone

Everything under `~/.cache/fork-workbench/` can be deleted. Afterwards run `sync --abort`, `build --abort` or `release --abort` for the operation that `status` lists as waiting. A repair that was committed is kept in the branch `workbench/<operation>` until then, and `--continue` restores its worktree.
