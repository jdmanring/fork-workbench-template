# Changes from upstream

Every deliberate difference that is not meant to go upstream. Patches that are meant to go upstream are listed in [upstream/pr-status.md](upstream/pr-status.md) instead.

An entry MUST say when it can be removed. Without that, nobody dares to remove it later.

| Path | Difference | Why it stays in the fork | Remove when |
|---|---|---|---|
| `workbench.toml`, `tooling/workbench.py`, `docs/fork/` | Added | Manages the fork | The fork ends |
| `.github/workflows/sync-upstream.yml` | Added | Scheduled sync | The fork ends |
