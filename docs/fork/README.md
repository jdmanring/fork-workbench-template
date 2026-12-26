# Fork management

This directory belongs to the fork. Upstream does not have it, and a sync never changes it.

| File | Purpose |
|---|---|
| [guide.md](guide.md) | Branches, daily work, settings, scheduled sync |
| [filing-guide.md](filing-guide.md) | Writing issues and pull requests that upstream accepts |
| [runbook.md](runbook.md) | What to do about each error message |
| [changes-from-upstream.md](changes-from-upstream.md) | Why the fork differs where it does so on purpose |
| [upstream/pr-status.md](upstream/pr-status.md) | State of every patch branch, partly generated |
| [upstream/issue-drafts/](upstream/issue-drafts/), [upstream/pr-drafts/](upstream/pr-drafts/) | Text to file upstream, one file per patch branch |

The [license](LICENSE) in this directory covers the workbench: `tooling/workbench.py`, `.github/workflows/sync-upstream.yml` and the documentation here. It does not change the license of the project, or of your patches.

## Daily commands

```bash
python3 tooling/workbench.py status                 # what is waiting where
python3 tooling/workbench.py sync                   # take new upstream commits
python3 tooling/workbench.py check                  # which patches need work
git switch -c fix/thing upstream-mirror             # start a patch
python3 tooling/workbench.py check --ready fix/thing  # before filing it
```
