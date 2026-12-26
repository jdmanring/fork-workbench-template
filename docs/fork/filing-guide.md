# Filing guide

How to file an issue and a pull request upstream so that a maintainer can act on them.

A person files. An agent may research, implement and write the drafts, but MUST NOT open issues or pull requests upstream.

## Before writing any code

Search upstream first. A conflict found after the work is done wastes the work.

- [ ] **Issues, open and closed.** A closed one may say that the maintainers decided against the change.
- [ ] **Open pull requests** in the same area. Offer help there instead of opening a competing one.
- [ ] **Discussions, roadmap and milestones.** Follow the approach planned there.
- [ ] **The contribution rules:** `CONTRIBUTING.md`, the issue and pull request templates, the target branch, sign-off or license agreements, and any rule about AI assistance.

Record what you found in the Filing Notes of the pull request draft.

## AI assistance

Follow upstream's rule. If it asks for disclosure, disclose. If it does not accept such contributions, do not file. If there is no rule, answer honestly when someone asks.

Whoever files MUST have read every line, run the change, and be able to explain it in review.

## The issue

File a new issue for each patch, unless upstream has one that covers exactly this. Refer to related issues with `Related to #N`.

**Title:** the broken behavior or the missing ability, under 80 characters, without "Bug:" in front.

**A bug report** needs:

- Version, operating system and install method
- Numbered steps that start from a defined state
- What should happen, and what happens instead
- The error output itself, not a description of it

**A feature request** needs the problem first, then the proposal, then the alternatives and why they are worse.

Use upstream's own template if there is one. [The example](upstream/issue-drafts/example-issue-draft.md) shows the format of a draft.

## The pull request

**Title:** in the style of upstream's recent commits, under 72 characters. Read it with `git log --oneline -20 upstream-mirror`.

**Body:** use the sections of upstream's `.github/pull_request_template.md`, and list the required ones as `pr_sections` in `workbench.toml`. Without a template, use these:

| Section | Content |
|---|---|
| Summary | What was wrong and what changes, for a reader who has not seen the issue. Start with the problem, not with "This PR". |
| Linked Issue | `Fixes #N` with the number of your issue |
| Type of Change | One checked box |
| How to Test | Numbered steps from a cold start that run the real program, and what to observe. Name the systems you tested on and those you did not. |
| Screenshots | For any visible change: the running program, before and after. Drag the images into the form; links into your fork may not work for reviewers. |

Tick a checklist item only after doing what it says. A draft is written before filing, so go through the boxes again when you file.

[The example](upstream/pr-drafts/example-pr-draft.md) shows the format of a draft. Everything from "Filing Notes" on stays in the fork.

## File it

- [ ] `python3 tooling/workbench.py check --ready fix/thing`. It reports a missing issue number until the next two steps are done.
- [ ] File the issue from `issue-drafts/fix-thing.md`.
- [ ] Put its number into `pr-drafts/fix-thing.md`, and run the check again. It MUST pass.
- [ ] Push the branch and open the pull request against the branch that upstream names.
- [ ] Add both links to [upstream/pr-status.md](upstream/pr-status.md).

## Common reasons for rejection

| Reason | Prevention |
|---|---|
| Duplicate of existing work | The search above |
| Several changes in one pull request | One branch per change |
| No steps to reproduce or to test | Numbered steps from a cold start |
| Wrong target branch | Read `CONTRIBUTING.md` |
| Does not apply any more | `workbench check` after every sync |
| Contains changes of the fork | `workbench check` reports them |
