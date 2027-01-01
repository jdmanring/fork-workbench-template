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

## Reading test 1, run here the same day

A reader was given `README.md` alone and could not ask anything. It answered eight of the nine questions.
The one it could not answer was question 6, where to look when the first command fails: the "If it fails"
table had a row for each message of the script, and none for a `git clone` that fails.

One row was added for that case. A second reader, which had not seen the page before the change, answered
all nine and cited the new row for question 6. That row quotes Git's own words, so
`test_the_messages_on_the_first_pages_exist` now skips a row that begins with `git `, as it already did for
the messages of Python and Git that it lists.

## Reading test 2, run here the same day

A reader was given `README.md`, `AGENTS.md` and `docs/fork/README.md`, and could follow their links. It
answered three of the four jobs.

- The default timeout of a gate: correct, and in both places that hold it.
- Run the tests: the command and the page it is written on were right, but what a passing run looks like
  was NOT SAID on any page.
- `sync --push` with its default: correct, from the command-line section, default off.
- Recover from a `CONFLICT`: correct, through the numbered steps of the runbook.

`CONTRIBUTING.md` now says what a passing run prints, and how a failing one ends.

## The tier the readers ran on

This standard puts the reading tests on the cheapest tier. On this machine that tier could not take the
request: it returned `Prompt is too long` twice, on two agent types, with a prompt of about 300 words, before
any file was read. The size came from the harness, not from the pages. Both runs above used the next tier
up. That makes them a stronger reader than the test asks for, so a gap they found is a gap a weaker reader
would find too, and the reverse does not follow: a weaker reader may still find one that these did not.

## What keeps the pages true

`DocsTest` had checked that each option name appears somewhere on a page, which a name inside a sentence
satisfies. It now also reads the command-line table and fails when a row is missing or a default differs
from the one argparse holds, which covers the positional arguments too. The check was broken on purpose,
first on `gates REVISION`, and its first version passed that break because it only looked at options, so
the test was corrected before the break was accepted.

## A review of the front page

The front page was put to a reviewer told to assume it oversells and to check every claim against the
code and the history. It returned three defects.

- The paragraph before step 1 said everything below runs inside the clone of the fork, and step 1 clones
  the workbench. A reader following it in order would put the workbench inside the fork, which step 2
  needs to be beside. It now says that steps 2 to 5 run in the clone and step 1 puts the workbench beside
  it.
- The first line promised every update of the original. A sync stops and asks before it accepts a
  rewritten history or a merge that deletes much of the tree, so the line now promises the updates as
  they come.
- "No numbered release yet" sat beside a script whose `--version` prints 0.1.0. It now says that no
  release is published and the first one will use the number the script already carries.

It also called the claim that the tests run on macOS too broad: GitHub runs them there for pull requests
and manual runs, and not for a push. The line now says which system runs them when.

## The other checks

- `check_standards.py fork-workbench`: 0 misses.
- `vale` over 11 pages: 0 errors, 0 warnings.
- The prose scan over the same pages: no em-dashes, no buzzwords, no "not just ... but", no empty
  signposting.
- `stet check --register technical` was not run, because `stet` is not installed on this machine.

