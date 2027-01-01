# Instructions for AI agents

Fork Workbench helps a person maintain a **fork**: their own version of somebody else's project, which is called **upstream**. It is one Python script and a guide. You install it into the clone of the fork. All work then happens in that clone, not in this repository.

## Find your job

| The person wants | Do this |
|---|---|
| To set up a fork | Do steps 1 to 6 below, in this order, and skip none |
| To work in a fork that is set up: change, update, release | Run `cd /path/to/fork && git show develop:docs/fork/README.md`, and follow that page instead of this one |
| A copy that stays identical to upstream | They do not need this. The "Sync fork" button on GitHub does it |
| To report a way to attack Fork Workbench or its users | Help to fill in the [private form](https://github.com/jdmanring/fork-workbench/security/advisories/new). NEVER open an issue for it: everybody can read those |
| To change Fork Workbench itself | Read [CONTRIBUTING.md](CONTRIBUTING.md) |

A fork is set up if `cd /path/to/fork && git show integration:workbench.toml` prints settings.

## Rules

- In every command, replace `/path/to/fork`, `/path/to/fork-workbench`, `https://github.com/example/widget` and everything in `<...>` with the real value.
- Run the commands in order, one at a time. If one fails, stop. Look for its message in the table at the end.
- NEVER invent a result. Say that a step is done only after you saw its output.
- Do these only if the person asks for that very step: `git push`, a release, an issue or a pull request, deleting a branch, `git push --force`.
- NEVER use `git reset --hard` or `git clean`. They destroy work that is not committed.

Ask the person before you start, if you do not know it:

1. What is the address of upstream?
2. Which branches of the fork have changes to keep? **Write the list down.** Step 5 is done once for each of them.
3. Which command builds or tests the project?

## Set up a fork

### 1. Check the computer and the clone

`/path/to/fork` MUST be a clone of the person's own fork, not of the original project. If there is none yet, fork the project first, with the Fork button on its page, and clone that copy.

```bash
python3 --version
git --version
cd /path/to/fork && git status --short
cd /path/to/fork && git rev-parse --is-shallow-repository
```

Python MUST be 3.11 or newer, and Git 2.38 or newer. `git status --short` MUST print nothing: if it prints files, ask the person what to do with them. The last command MUST print `false`: if it prints `true`, run `cd /path/to/fork && git fetch --unshallow`.

### 2. Get Fork Workbench and install it

Put it beside the fork, not into it:

```bash
git clone https://github.com/jdmanring/fork-workbench /path/to/fork-workbench
cd /path/to/fork && python3 /path/to/fork-workbench/tooling/workbench.py init --upstream https://github.com/example/widget
```

If `git remote -v` in the fork shows the original project already, under a name such as `original`, end the second command with `init --remote original` instead.

The output MUST contain `Created upstream-mirror` and `Created develop.` It names the gates that it found. The person's own branches have not changed.

### 3. Set the gates

A **gate** is a command that MUST succeed before a branch moves, such as a build or a test.

```bash
cd /path/to/fork && git switch integration
```

Open `/path/to/fork/workbench.toml`. It MUST end with the commands that build or test this project, in this form:

```toml
[[gate]]
name = "test"
run = "python3 -P -m unittest"
```

NEVER write a gate that always succeeds, such as `true`. Then run the gates:

```bash
cd /path/to/fork && python3 tooling/workbench.py gates
```

The last line MUST start with `passed:`. If a gate fails, correct its command, or install what is missing. Do not go on before it passes.

### 4. Save this state

Do this **before step 5**. Settings that are not committed follow you to the next branch, and `status` then warns.

The first command leaves a note for the next agent, in the `AGENTS.md` of the fork. Copy it as it is:

```bash
cd /path/to/fork && printf '%s\n' 'This is a fork, and each kind of change belongs on another branch.' 'Before you edit a file, run: git show develop:docs/fork/README.md' 'Find each job in its table, and run the command given there first.' >> AGENTS.md
cd /path/to/fork && git add AGENTS.md workbench.toml && git commit -m "Set the gates, and tell agents how to work here"
cd /path/to/fork && git tag LKG-start
cd /path/to/fork && git switch develop && git merge --no-edit integration
```

### 5. Bring in the changes that the fork already has

So far, `develop` has none of the person's changes. Do this step **once for each branch on your list**. Look at the branch first:

```bash
cd /path/to/fork && git log --oneline upstream-mirror..origin/<branch>
```

**If all these commits belong to this one change,** bring it in, under a name that starts with `fix/` or `feat/`:

```bash
cd /path/to/fork && git branch --no-track fix/<name> origin/<branch>
cd /path/to/fork && git switch develop
cd /path/to/fork && git cherry-pick upstream-mirror..fix/<name>
```

**If the commits of another branch on your list are there too,** this branch builds on that one. Bring in the other one first. Then take **only the rest**, or the first change comes in twice:

```bash
cd /path/to/fork && git branch --no-track fix/<second name> origin/<second branch>
cd /path/to/fork && git switch develop
cd /path/to/fork && git cherry-pick fix/<name>..fix/<second name>
```

**If the changes are on `main`, or one branch has several changes,** follow [Bring in changes you already have](docs/fork/guide.md#bring-in-changes-you-already-have).

### 6. Prove it

```bash
cd /path/to/fork && python3 tooling/workbench.py status
cd /path/to/fork && python3 tooling/workbench.py check
cd /path/to/fork && python3 tooling/workbench.py build
cd /path/to/fork && git diff --stat develop candidate
```

You are finished **only if all of this is true**. If one line is not, go back to the step in brackets:

- [ ] `status` prints no `warning:`. If it does, do the numbered steps that it prints, and run it again.
- [ ] `check` names every branch on your list, each with `applies`. (step 5)
- [ ] `build` ends with `(passed: ...)`, and prints no `LEFT OUT`. (step 5)
- [ ] `git diff --stat develop candidate` prints nothing. (step 5)

Report to the person: the output of these four commands, the gates that you set, and what you decided without asking. Nothing has been published. Ask whether to push `upstream-mirror`, `integration`, `develop`, the tag `LKG-start` and the branches from step 5.

## If a command fails

| Message | Cause | Do this |
|---|---|---|
| `run this inside a clone of your fork` | You are in another folder | Start the command with `cd /path/to/fork &&` |
| `this is Fork Workbench itself` | You are in this repository | The same |
| `this clone is shallow` | The history is missing | `cd /path/to/fork && git fetch --unshallow` |
| `already set up` | Somebody ran `init` before | Do not run it again. See "Find your job" |
| `remote 'upstream' already points to` | The clone knows an upstream | If the address is right, run `init` without `--upstream`. If not, ask the person |
| `upstream already has ... which this would overwrite` | Upstream has files with the same names | Stop, and tell the person |
| `git cannot create the branch` | An existing branch is in the way | Run the `git branch -m` command that the message shows |
| `no gates are configured` | Step 3 is not done | Do step 3 |
| `can't open file ... tooling/workbench.py` | A patch branch does not have the script | `cd /path/to/fork && git switch develop` |
| `Please tell me who you are` | Git has no name and address for commits | Ask the person for both. NEVER invent them |
| `CONFLICT` in a cherry-pick | Two changes touch the same lines | Do the steps of [Resolve a conflict](docs/fork/runbook.md#resolve-a-conflict) |

Every other message is in [docs/fork/runbook.md](docs/fork/runbook.md).

## If you change Fork Workbench itself

[CONTRIBUTING.md](CONTRIBUTING.md) has the rules and the commands for the tests. The script uses the standard library of Python 3.11 alone. Every change in behavior needs a test that fails without it.
