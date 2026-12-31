# Reading test, 2026-12-31

The studio manager ran reading test 2 on 2026-12-31 and reported 3 of 4 answers correct. This page records
what was asked, what failed, and the change made in answer to it. It does not grade the project.

## What was asked

A reader on `slot:haiku` was given `README.md`, `docs/README.md` and `AGENTS.md`, and could follow the
links on those pages. It was asked to do four jobs, naming the page and the step it would follow:

1. Change one named behavior, which means finding the file that holds it.
2. Run the tests, and say what a passing run looks like.
3. Explain one flag or setting, including its default.
4. Recover from one failure the project can have.

## Score

Three of four. The reader did not invent a flag. It found nowhere to read one from.

## The gap

Question 3, the flags. The script's options were in `python3 tooling/workbench.py --help` and in no page.
Three of them were named only in passing, inside sentences or an example command, with no default:

- `init --remote` (default `upstream`), named in the walkthrough as `--remote NAME`.
- `init --branch` (default: upstream's default branch), named in the walkthrough as `--branch NAME`.
- `--push`, on `sync` and `release`, named in the guide and the walkthrough but never with its default
  of off.

`gates [REVISION]` was missing from every page, though the guide mentions running `gates develop`.

A test in `DocsTest` checks that every option name appears somewhere in the pages. It passed, because a
name in a sentence counts. It checks presence, not the default and not the reader's job, and the reader
had no page to look one up on.

## What changed

- `docs/fork/guide.md` has a new section, "Command line", with one row for each option of every
  subcommand: its name, its default, and what it does. It includes the two option groups that take no
  value and are off unless added, `--continue`/`--abort` and `--ready`/`--json`, and the option of each
  command that takes a positional argument: `gates [REVISION]`, defaulting to `HEAD`; `check [BRANCH]`,
  defaulting to every patch branch; `rollback --tag`, defaulting to the newest LKG tag before the
  current commit.
- The guide's own table has a row pointing at the new section, so a reader who asks "which option, and
  what is its default" finds it from the top of the page.

The option names and defaults were taken from `make_parser` in `tooling/workbench.py`, and the defaults
the script computes at run time (`vYYYY.MM.DD` for `--tag`, the newest LKG tag for `rollback`) were read
from the code, not from `--help`.
