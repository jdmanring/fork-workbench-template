# Walkthrough: from an upstream project to a fork of your own

Do these steps once, in order. At the end you have a fork with your own changes, a name of its own, and a release, and you have brought it up to date with upstream.

The example forks a small Python program, `example/widget`, into `you/widget`. Every command is complete and is run from the top of your clone, unless a step says otherwise. Substitute your own values:

| In the example | Your value |
|---|---|
| `https://github.com/example/widget` | The project you fork, called **upstream** |
| `https://github.com/you/widget` | Your fork, called **origin** |
| `python3 -P -m unittest` | The command that tests the project |
| `fix/empty-name` | A branch name for your change, starting with `fix/` or `feat/` |
| Gadget | The name of your version |

You need Git 2.38 and Python 3.11, or newer.

## The idea

Upstream keeps changing, and so do you. The two are kept on separate branches, so that you can always tell them apart:

```
upstream ──> upstream-mirror ──> integration ──> develop ──> main
             exactly upstream    + what makes    + your      releases
                    │              it your fork    patches
                    └──> fix/..., feat/...  ─────────┘
                         one branch per patch
```

- A **patch** is a change that upstream could want too. It starts from `upstream-mirror`, so it can be sent there.
- **Fork-only work** is what upstream would not want, such as your name and your settings. It goes to `integration`.
- A **gate** is a command that must succeed before a branch moves, such as the tests.

## 1. Fork and clone

On GitHub, open the upstream project and choose **Fork**. Then clone your fork, and Fork Workbench beside it:

```bash
git clone https://github.com/you/widget
git clone https://github.com/jdmanring/fork-workbench
cd widget
```

Do not use `--depth`. The history is needed to compare the two sides.

## 2. Set up the branches

```bash
python3 ../fork-workbench/tooling/workbench.py init --upstream https://github.com/example/widget
git switch integration
```

You should see:

```text
Created upstream-mirror at 1a2b3c4 (upstream/main) and integration on top of it.
Created develop.
```

If the clone already has a remote for the original project under another name, use `--remote NAME` instead of `--upstream`. To follow a branch other than upstream's default, add `--branch NAME`.

`integration` and `develop` now have the script `tooling/workbench.py`, its settings `workbench.toml`, and this documentation in `docs/fork/`. Your `main` is as it was.

If your fork already has changes on `main`, they are still there, and only there. After step 3, [bring them in](guide.md#bring-in-changes-you-already-have).

## 3. Choose the gates

`init` suggests gates for the kinds of project it recognizes. Open `workbench.toml` and make sure that it ends with the commands that build and test this project:

```toml
[[gate]]
name = "test"
run = "python3 -P -m unittest"
```

If the tests do not run on your computer, use the command that builds the project. NEVER write a gate that always passes, such as `true`: every broken update and release would pass it.

Run them. They MUST pass before you go on, or no later step can tell whether a change broke something:

```bash
# edit workbench.toml
python3 tooling/workbench.py gates
```

You should see:

```text
-- gate test: passed in 0.1s
passed: test
```

Save the settings, mark this state as the first good one, and publish the branches:

```bash
git commit -am "Set the gates"
git tag LKG-start
git switch develop
git merge --no-edit integration
git push origin upstream-mirror integration develop LKG-start
```

`LKG` stands for "last known good". With this first tag, even your first update can be undone.

On GitHub, make `develop` the default branch, under **Settings > General**.

## 4. Make your first change

Start a patch from `upstream-mirror`, so that it contains nothing but this change:

```bash
git switch -c fix/empty-name upstream-mirror
# edit the code and its tests
git commit -am "Greet someone without a name"
```

Then take it into `develop`, which collects all your patches:

```bash
git switch develop
git cherry-pick upstream-mirror..fix/empty-name
git push origin develop fix/empty-name
```

Keep the branch `fix/empty-name`. It is the clean copy, which you can send to upstream and carry over to its next version.

A patch branch has neither `tooling/workbench.py` nor `docs/fork/`, because upstream does not have them. Switch back to `develop` before you use them, as above.

## 5. Give the fork its own name

Skip this step if only you will use the fork. Otherwise, people have to know whose program they have, and their bug reports have to reach you and not upstream.

This is fork-only work, so it goes to `integration` first:

```bash
git switch -c fork/identity integration
# edit the name, the README and the address for bug reports
# edit workbench.toml
git commit -am "Name the fork Gadget"
```

In `workbench.toml`, add `README.md` to `protected`, so that an update never replaces yours:

```toml
protected = [
    "README.md",
    "workbench.toml",
    "tooling/workbench.py",
    ".github/workflows/sync-upstream.yml",
    "docs/fork/",
]
```

Add a gate at the end, because an update can bring upstream's address back in another file:

```toml
[[gate]]
name = "contacts"
run = "! git grep -nIi 'github[.]com/example/widget/issues' -- ':!docs/fork' ':!workbench.toml'"
fork_only = true
```

`fork_only` says that upstream itself cannot pass this gate, so it is not held against your patches.

Then check it and take it into `develop`:

```bash
git switch integration
git merge --no-edit fork/identity
python3 tooling/workbench.py gates
git switch develop
git merge --no-edit integration
git push origin integration develop
```

The guide lists [everything that a name of its own involves](guide.md#give-the-fork-its-own-identity), such as update checks, icons and license notices.

## 6. Release it

First let the workbench put the fork together from its parts, `integration` plus every patch branch, and compare the result with `develop`:

```bash
python3 tooling/workbench.py build
```

You should see:

```text
  merged: fix/empty-name
develop has the same content.
```

If it says that `develop` differs, some work is in no patch branch. `git diff candidate develop` shows it.

Then release. This merges `develop` into `main`, runs the gates on the result, tags it, and publishes both:

```bash
python3 tooling/workbench.py release --tag v1.0-fork.1 --push
```

You should see:

```text
main is now 1a2b3c4, tagged v1.0-fork.1 (passed: test, contacts)
```

If `main` does not exist, because upstream calls its branch `master`, see [Release](guide.md#release).

## 7. Take in an update from upstream

Do this whenever upstream has something new. The more often, the smaller each step is.

```bash
git switch develop
python3 tooling/workbench.py sync --push
```

You should see:

```text
Merging 1 upstream commit up to 1a2b3c4
integration is now 1a2b3c4 (passed: test, contacts)
Tagged LKG-20260803-203600
To take it into develop: git switch develop && git merge --no-edit integration
Pushed upstream-mirror
```

`integration` has moved only because the gates passed. Take it into `develop`, and look at whether your patches still fit the new version:

```bash
git merge --no-edit integration
python3 tooling/workbench.py check
```

You should see:

```text
1 checked against upstream 1a2b3c4: 0 need work.
```

Then release as in step 6:

```bash
python3 tooling/workbench.py build
python3 tooling/workbench.py release --tag v1.1-fork.1 --push
git push origin develop
```

## 8. When an update does not fit

Sooner or later, upstream changes a line that you changed too. The output says what to do, and nothing of yours has been touched.

**`sync` stops.** The update waits in a folder of its own, which the output names:

```bash
python3 tooling/workbench.py sync --push || true
```

```text
1 file in conflict:
  widget.py
Changed there by these commits, newest first. 'git show <commit>' has the reason:
  1a2b3c4 Widget 2.0
integration was not touched. The merge waits in a folder of its own. To finish it:
```

The output goes on with the three steps, with the real folders filled in. Go to the folder, settle the conflict between the `<<<<<<<` and `>>>>>>>` lines, and commit. Then return to your clone and continue:

```bash
cd <the folder that the output names>
# edit widget.py
git commit --all --no-edit
cd -
python3 tooling/workbench.py sync --continue --push
git merge --no-edit integration
```

A failed gate is repaired in the same way. To drop the update instead, run `python3 tooling/workbench.py sync --abort`.

**`check` says that a patch `conflicts`.** The patch was written for an older version. Bring it up to date with `git rebase upstream-mirror fix/empty-name`, where the upper side of the conflict is upstream's. `git diff upstream-mirror fix/empty-name` must then show your change and nothing else. Return with `git switch develop`.

**`git merge --no-edit integration` stops in `develop`.** It is the same patch, meeting the same change. The runbook has the steps, under [Resolve a conflict](runbook.md#resolve-a-conflict).

**The update turns out to be bad later.** The guide says how to [undo it](guide.md#undo-a-sync), even after a release.

The [runbook](runbook.md) has an entry for each message.

## 9. Offer a patch to upstream

What upstream accepts, you no longer have to maintain. Copy the two example drafts and fill them in:

```bash
git switch integration
cp docs/fork/upstream/issue-drafts/example-issue-draft.md docs/fork/upstream/issue-drafts/fix-empty-name.md
cp docs/fork/upstream/pr-drafts/example-pr-draft.md docs/fork/upstream/pr-drafts/fix-empty-name.md
# edit both drafts
git add docs/fork
git commit -m "Draft the report for fix/empty-name"
python3 tooling/workbench.py check --ready fix/empty-name
```

The last command runs the gates on upstream plus your patch alone, and names what is missing in the drafts. When it reports `0 need work`, file both yourself. The [filing guide](filing-guide.md) says how.

## From here on

| When | Do |
|---|---|
| You want to change something | Step 4 for a patch, step 5 for fork-only work |
| Upstream has something new | Step 7. It can [run every night on GitHub](guide.md#scheduled-sync-on-github) |
| You want to publish | Step 6 |
| Something stopped with a message | The [runbook](runbook.md) |
| You want to know more about a step | The [guide](guide.md) |
| An AI agent works in the fork | [Tell it about the rules](README.md#tell-your-ai-agent) |
