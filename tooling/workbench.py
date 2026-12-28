#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 James Manring. The license text is in docs/fork/LICENSE.
"""Maintain a fork whose changes are meant to go upstream.

Commands:
    init        set up the branches, settings and files in a fork
    status      how far each branch is behind the one before it
    gates       run the configured gates on a clean checkout of a commit
    sync        merge new upstream commits into integration, if the gates pass
    check       test every patch branch against the newest upstream
    build       rebuild a candidate branch from integration plus the patch branches
    release     merge develop into the release branch, if the gates pass, and tag it
    rollback    return integration to an earlier last-known-good (LKG) tag

Settings come from workbench.toml at the top of the repository. Merges and gates
run in a separate worktree under the user cache directory, so the checkout you
are working in is never switched, and a gate sees committed files only.

Needs Python 3.11 and Git 2.38, and nothing else.
"""

import sys

if __name__ == "__main__" and not sys.flags.safe_path:
    # Python looks here first, and upstream can add a file such as tooling/json.py. It would run
    # instead of the standard library, even in the job that holds the token. This is why there is
    # no "from __future__ import" above: that is an import from the same place.
    del sys.path[0]

import argparse
import collections
import contextlib
import fnmatch
import functools
import hashlib
import io
import itertools
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import time
import tomllib
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, TextIO

try:
    import fcntl
except ImportError:  # Windows. Two runs at once are not kept apart there.
    fcntl = None

VERSION = "0.1.0"
# A fork under a new name renames directories. Files that upstream adds to the old one follow.
FOLLOW_RENAMES = ("-c", "merge.directoryRenames=true")
CONFIG_NAME = "workbench.toml"
CONFLICT = re.compile(r"^<{7} [^\n]*\n(.*?)(?:^\|{7}[^\n]*\n.*?)?^={7}\n(.*?)^>{7} [^\n]*\n", re.MULTILINE | re.DOTALL)
RUN = "python3 tooling/workbench.py"  # Messages name complete commands, which can be run as they are.

# Git exports these inside hooks. Any of them would point the commands below at
# another repository or index than the one named by their working directory.
REPOSITORY_VARIABLES = (
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_PREFIX",
    "GIT_NAMESPACE", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
)


class WorkbenchError(Exception):
    """A condition the user has to act on. The message is printed as it is."""


class StoppedForUser(WorkbenchError):
    """Work was left in place for the user to finish."""


def say(message: str = "", stream: TextIO | None = None) -> None:
    out = stream or sys.stdout
    try:
        print(message, file=out, flush=True)
    except BrokenPipeError:
        # The reader has gone, as after '| head'. The work goes on, and so does that of the gates.
        with open(os.devnull, "w") as nowhere:
            os.dup2(nowhere.fileno(), out.fileno())


def warn(message: str) -> None:
    say(f"warning: {message}", sys.stderr)


def settled(text: bytes, like: bytes, hunks: Sequence[tuple[int, int, int, int]]) -> bytes | None:
    """The text with each marked conflict replaced by what the other text has there. None if nothing is marked."""
    # Not splitlines: it also ends a line at characters where Git, which has counted the lines, does not.
    (lines, others), inside, depth = (re.findall(rb"[^\n]*\n|[^\n]+", side) for side in (text, like)), set(), 0
    for number, line in enumerate(lines):
        depth += line.startswith(b"<<<<<<< ")
        if depth:
            inside.add(number)
        depth -= depth > 0 and line.startswith(b">>>>>>> ")
    if not inside:
        return None
    result, at = [], 0
    for start, end, first, last in hunks:
        result += lines[at:start]
        result += lines[start:end] if inside.isdisjoint(range(start, max(end, start + 1))) else others[first:last]
        at = end
    return b"".join([*result, *lines[at:]])


def quoted(paths: Sequence[str]) -> str:
    """File names for a printed command. The shell takes them as they are, and so does Git, for which [id].txt is also a pattern."""
    return shlex.join(f":(literal){path}" if path.startswith(":") or set(path) & set("*?[\\") else path for path in paths)


def some(paths: Sequence[str]) -> str:
    return ", ".join(paths[:5]) + (f" and {len(paths) - 5} more" if len(paths) > 5 else "")


def plural(count: int, noun: str) -> str:
    return f"{count} {noun}" + ("" if count == 1 else "s")


# ── Settings ────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Gate:
    name: str
    run: str
    blocking: bool = True
    timeout: float = 3600
    fork_only: bool = False  # Checks what upstream does not have, such as the fork's name.


@dataclass(frozen=True)
class Branches:
    mirror: str = "upstream-mirror"
    integration: str = "integration"
    develop: str = "develop"
    release: str = "main"
    candidate: str = "candidate"


@dataclass(frozen=True)
class Patches:
    branches: tuple[str, ...] = ("fix/*", "feat/*", "perf/*", "refactor/*", "test/*", "docs/*", "chore/*")
    ignore: tuple[str, ...] = ()
    order: tuple[str, ...] = ()
    max_commits: int = 3
    forbidden: tuple[str, ...] = ()
    drafts: str = "docs/fork/upstream"
    pr_sections: tuple[str, ...] = ("Summary", "Linked Issue", "Type of Change", "How to Test")


@dataclass(frozen=True)
class Config:
    upstream_remote: str = "upstream"
    upstream_branch: str = "main"
    origin_remote: str = "origin"
    protected: tuple[str, ...] = ()
    max_deleted_files: int = 100
    max_deleted_percent: float = 50
    branches: Branches = field(default_factory=Branches)
    patches: Patches = field(default_factory=Patches)
    gates: tuple[Gate, ...] = ()

    @property
    def upstream_ref(self) -> str:
        return f"refs/remotes/{self.upstream_remote}/{self.upstream_branch}"


def build_section(cls: type, table: Any, where: str) -> Any:
    """Turn a TOML table into a dataclass. A misspelled key is an error, because a
    setting that is silently ignored looks the same as one that works."""
    if not isinstance(table, dict):
        raise WorkbenchError(f"{where} must be a table")
    known = {f.name: f for f in fields(cls)}
    for key, value in table.items():
        if key not in known:
            raise WorkbenchError(
                f"{where} has an unknown setting {key!r}; known: {', '.join(sorted(known))}"
            )
        declared = known[key].type
        kind = declared.__name__ if isinstance(declared, type) else str(declared)
        if kind.startswith("tuple[str"):
            valid = isinstance(value, list) and all(isinstance(v, str) and v for v in value)
        elif kind == "bool":
            valid = isinstance(value, bool)
        elif kind in ("int", "float"):
            numeric = int if kind == "int" else (int, float)
            valid = isinstance(value, numeric) and not isinstance(value, bool) and value >= 0
        elif kind == "str":
            valid = isinstance(value, str) and value != ""
        else:
            valid = True  # A nested section, already converted by the caller.
        if not valid:
            raise WorkbenchError(f"{where}: {key} must be a non-empty {kind}, not {value!r}")
    values = {k: tuple(v) if isinstance(v, list) else v for k, v in table.items()}
    try:
        return cls(**values)
    except TypeError as error:
        raise WorkbenchError(f"{where}: {error}") from None


def parse_config(text: str) -> Config:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise WorkbenchError(f"{CONFIG_NAME}: {error}") from None
    tables = data.pop("gate", [])
    if not isinstance(tables, list) or "gates" in data:
        raise WorkbenchError(f"{CONFIG_NAME}: write each gate as a [[gate]] section")
    gates = tuple(build_section(Gate, table, "[[gate]]") for table in tables)
    if len({gate.name for gate in gates}) != len(gates):
        raise WorkbenchError(f"{CONFIG_NAME}: two gates have the same name")
    for gate in gates:
        if re.fullmatch(r"\s*((/usr)?/bin/true|true|:|exit 0|echo\b[^;&|<>$`]*)?\s*(#.*)?", gate.run):
            raise WorkbenchError(
                f"{CONFIG_NAME}: gate {gate.name!r} checks nothing, so every broken update and release would pass. "
                "Use the command that builds the project, and add its tests if they pass"
            )
    data["branches"] = build_section(Branches, data.get("branches", {}), "[branches]")
    data["patches"] = build_section(Patches, data.get("patches", {}), "[patches]")
    for pattern in data["patches"].forbidden:
        try:
            re.compile(pattern)
        except re.error as error:
            raise WorkbenchError(f"[patches]: forbidden pattern {pattern!r}: {error}") from None
    config = replace(build_section(Config, data, CONFIG_NAME), gates=gates)
    names = [getattr(config.branches, f.name) for f in fields(Branches)]
    for name in (*names, config.upstream_remote, config.upstream_branch, config.origin_remote):
        # The messages print commands with these names, and people and agents run them as they are.
        if shlex.quote(name) != name or name.startswith("-"):
            raise WorkbenchError(f"{CONFIG_NAME}: {name!r} is no plain name; use letters, digits and any of . _ / + -")
    if len(set(names)) != len(names):
        raise WorkbenchError(f"{CONFIG_NAME}: two entries of [branches] name the same branch")
    for path in config.protected:
        parts = PurePosixPath(path).parts
        if not parts or path.startswith(("/", ":")) or ".." in parts:
            raise WorkbenchError(
                f"{CONFIG_NAME}: protected path {path!r} must be a file or directory in the repository"
            )
    return config


# ── Git ─────────────────────────────────────────────────────────────────────


class Git:
    """Runs git in one directory. Paths given to git are literal, not patterns."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def run(self, *args: str, check: bool = True, quiet_hooks: bool = False) -> subprocess.CompletedProcess[str]:
        command = ["git"]
        if quiet_hooks:
            command += ["-c", f"core.hooksPath={os.devnull}"]
        done = subprocess.run([*command, *args], check=False, cwd=self.root, capture_output=True, env={**os.environ, "GIT_LITERAL_PATHSPECS": "1"})
        # Not with text=True, which turns each CRLF into LF, so that a change of line ends alone would look like none.
        result = subprocess.CompletedProcess(done.args, done.returncode, *(part.decode("utf-8", "surrogateescape") for part in (done.stdout, done.stderr)))
        if check and result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            raise WorkbenchError(f"git {' '.join(args)} failed ({result.returncode}):\n{detail}")
        return result

    def out(self, *args: str) -> str:
        return self.run(*args).stdout.rstrip("\n")

    def lines(self, *args: str) -> list[str]:
        return self.out(*args).splitlines()

    def paths(self, *args: str) -> list[str]:
        """Output of a command given -z, so that no file name is quoted or split."""
        return [p for p in self.run(*args).stdout.split("\0") if p]

    def commit(self, name: str) -> str | None:
        result = self.run("rev-parse", "--verify", "--quiet", "--end-of-options", f"{name}^{{commit}}", check=False)
        return result.stdout.strip() if result.returncode == 0 else None

    def branch(self, name: str) -> str | None:
        return self.commit(f"refs/heads/{name}")

    def is_ancestor(self, older: str, newer: str) -> bool:
        result = self.run("merge-base", "--is-ancestor", older, newer, check=False)
        if result.returncode not in (0, 1):
            raise WorkbenchError(f"cannot compare {older} with {newer}:\n{result.stderr.strip()}")
        return result.returncode == 0

    def count(self, *revisions: str) -> int:
        return int(self.out("rev-list", "--count", *revisions))

    def short(self, name: str) -> str:
        return self.out("rev-parse", "--short", name)

    def merge_tree(self, ours: str, theirs: str) -> tuple[str, list[str]]:
        """Merge two commits without a checkout: the resulting tree and the conflicting paths."""
        result = self.run(
            *FOLLOW_RENAMES, "merge-tree", "--write-tree", "--no-messages", "--name-only", "-z", ours, theirs, check=False
        )
        if result.returncode not in (0, 1):
            raise WorkbenchError(f"cannot merge {theirs} into {ours}:\n{result.stderr.strip()}")
        tree, *conflicts = [part for part in result.stdout.split("\0") if part]
        return tree, conflicts

    def commit_tree(self, tree: str, *parents: str) -> str:
        """A commit that no branch has, to compare with."""
        identity = ("-c", "user.name=workbench", "-c", "user.email=workbench@localhost", "-c", "commit.gpgSign=false")
        return self.out(*identity, "commit-tree", tree, *(part for p in parents for part in ("-p", p)), "-m", "compare")

    def raw(self, *args: str, given: bytes = b"", index: str | None = None) -> bytes:
        """For the content of files, which can have any encoding and any line ends."""
        env = {**os.environ, "GIT_LITERAL_PATHSPECS": "1"} | ({"GIT_INDEX_FILE": index} if index else {})
        result = subprocess.run(["git", *args], check=False, cwd=self.root, capture_output=True, input=given, env=env)
        if result.returncode != 0:
            raise WorkbenchError(f"git {' '.join(args)} failed ({result.returncode}):\n{result.stderr.decode(errors='replace').strip()}")
        return result.stdout

    def settle(self, tree: str, conflicts: Sequence[str], like: str) -> str:
        """Settle the conflicts in a tree the way another commit has done it, and take nothing else from there."""
        rows = []
        for path in conflicts:
            theirs = self.raw("ls-tree", "-z", like, "--", path)
            if not theirs:
                rows.append(b"0 " + b"0" * len(tree) + b"\t" + os.fsencode(path) + b"\0")
                continue
            has_it = self.raw("ls-tree", "-z", tree, "--", path)
            text = self.raw("cat-file", "blob", f"{tree}:{path}") if has_it.split(b" ")[1:2] == [b"blob"] else b""
            if theirs.split(b" ")[1] == b"blob" and (merged := settled(text, self.raw("cat-file", "blob", f"{like}:{path}"), self.hunks(tree, like, path))):
                sha = self.raw("hash-object", "-w", "--stdin", given=merged).strip()
                theirs = theirs.split(b" ")[0] + b" blob " + sha + b"\t" + os.fsencode(path) + b"\0"
            rows.append(theirs)
        with tempfile.TemporaryDirectory() as folder:
            index = str(Path(folder) / "index")
            self.raw("read-tree", tree, index=index)
            self.raw("update-index", "-z", "--index-info", given=b"".join(rows), index=index)
            return self.raw("write-tree", index=index).decode().strip()

    def counted(self, before: str, after: str, path: str) -> collections.Counter[str]:
        """How often a change adds and removes each line of a file, with the sign. Empty for a binary file."""
        rows = self.out("diff", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames", "-U0", before, after, "--", path)
        return collections.Counter(row for row in rows.partition("\n@@")[2].split("\n") if row[:1] in ("+", "-"))

    def mode(self, commit: str, path: str) -> str:
        """Whether a file is executable, a link or a submodule, which no line shows. Empty for a file that is not there."""
        return self.out("ls-tree", commit, "--", path).partition(" ")[0]

    def hunks(self, before: str, after: str, path: str) -> list[tuple[int, int, int, int]]:
        """What differs, as line numbers from 0: start and end in one file, start and end in the other."""
        found = []
        for row in self.out("diff", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames", "-U0", before, after, "--", path).split("\n"):
            if match := re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", row):
                a, many, b, more = (int(number or 1) for number in match.groups())
                a, b = a - (many > 0), b - (more > 0)  # Of an empty range, Git names the line before it.
                found.append((a, a + many, b, b + more))
        return found

    def carry(self, before: str, after: str, onto: str) -> tuple[str, list[str]]:
        """Apply the change between two commits or trees to a third, by content alone, whatever their histories are."""
        start = self.commit_tree(f"{before}^{{tree}}")
        sides = [self.commit_tree(f"{side}^{{tree}}", start) for side in (onto, after)]
        return self.merge_tree(sides[0], sides[1])

    def holds(self, before: str, after: str, target: str) -> bool:
        """Whether a commit has the change between two others already, by content.

        A merge that adds nothing shows it. But if the change looks like the code beside it, and that code has changed since,
        Git adds it a second time without a conflict. Then it is there if taking it out and putting it back changes nothing,
        and if the lines that it adds are there. A change that only removes lines passes the first test when it is missing."""
        content = self.out("rev-parse", f"{target}^{{tree}}")
        tree, conflicts = self.carry(before, after, target)
        if tree == content and not conflicts:
            return True
        if conflicts:
            return self.applies(after, before, target) and not self.applies(before, after, target)
        without, conflicts = self.carry(after, before, target)
        if conflicts or without == content or self.carry(before, after, without) != (content, []):
            return False
        blocks = 0
        for path in self.paths("diff", "--no-renames", "--name-only", "-z", before, after):
            new, now = (self.run("show", f"{side}:{path}", check=False).stdout for side in (after, target))
            lines = new.split("\n")
            for _, _, first, last in self.hunks(before, after, path):
                block = "\n".join(lines[first:last])
                blocks += bool(block.strip())
                if now.count(block) < new.count(block):
                    return False
        return blocks > 0

    def applies(self, before: str, after: str, target: str) -> bool:
        """Whether the change between two commits fits a third as a patch: with the lines around it, and nothing merged."""
        change = self.raw("diff", "--binary", "--full-index", "--no-ext-diff", "--no-textconv", "--no-renames", before, after)
        with tempfile.TemporaryDirectory() as folder:
            index = str(Path(folder) / "index")
            self.raw("read-tree", target, index=index)
            try:
                self.raw("apply", "--cached", "--check", "--whitespace=nowarn", index=index, given=change)
            except WorkbenchError:
                return False
        return True

    def unmerged(self) -> list[str]:
        return self.paths("diff", "--name-only", "--diff-filter=U", "-z")

    def tracked_changes(self) -> list[str]:
        return self.lines("status", "--porcelain", "--untracked-files=no")

    def uncommitted(self) -> list[str]:
        """Like tracked_changes, with new files that nobody added yet."""
        return self.lines("status", "--porcelain", "--untracked-files=normal")

    def leftovers(self) -> list[str]:
        """Work that is in no commit: changed files, and files upstream never had. Files that only upstream
        once had are left out, because restoring a protected file leaves those on purpose."""
        untracked = self.paths("ls-files", "--others", "--exclude-standard", "-z")
        unknown = {path for path in untracked if not self.run("log", "-1", "--format=%h", "--", path).stdout.strip()}
        return [*self.tracked_changes(), *(path for path in untracked if path in unknown)]


# ── Workbench ───────────────────────────────────────────────────────────────


@dataclass
class GateReport:
    passed: list[str] = field(default_factory=list)
    warned: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: str | None = None

    def summary(self) -> str:
        parts = [("passed", self.passed), ("warned", self.warned), ("skipped", self.skipped)]
        parts.append(("failed", [self.failed] if self.failed else []))
        return "; ".join(f"{label}: {', '.join(names)}" for label, names in parts if names)


@dataclass
class Patch:
    branch: str
    commit: str
    state: str = "applies"  # or: conflicts, landed, empty
    commits: int = 0
    in_develop: str = "?"
    drafts: str = "none"
    conflicts: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    landed_note: str = ""

    @property
    def needs_work(self) -> bool:
        return self.state == "conflicts" or bool(self.problems)

    def notes(self) -> str:
        notes = list(self.problems)
        if self.conflicts:
            more = f" and {len(self.conflicts) - 3} more" if len(self.conflicts) > 3 else ""
            notes.insert(0, "conflicts in " + ", ".join(self.conflicts[:3]) + more)
        if self.state == "landed":
            notes.insert(0, self.landed_note)
        return "; ".join(notes)


def patch_table(patches: Sequence[Patch]) -> str:
    rows = [("Branch", "State", "Commits", "In develop", "Drafts", "Notes")]
    rows += [
        (f"`{p.branch}`", p.state, str(p.commits), p.in_develop, p.drafts, p.notes().replace("|", "\\|"))
        for p in patches
    ]
    widths = [max(len(row[i]) for row in rows) for i in range(5)]
    lines = ["| " + " | ".join([*(c.ljust(w) for c, w in zip(row, widths, strict=False)), row[5]]) + " |" for row in rows]
    lines.insert(1, "|" + "|".join("-" * (w + 2) for w in widths) + "|-------|")
    return "\n".join(lines)


def draft_problems(text: str, sections: Sequence[str]) -> list[str]:
    """What is still missing from a PR draft before its text can be pasted upstream."""
    text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
    text = re.split(r"(?mi)^##\s+Filing Notes", text)[0]
    problems = []
    bodies = {}
    for part in re.split(r"(?m)^##\s+", text)[1:]:
        title, _, body = part.partition("\n")
        bodies[title.strip().lower()] = body.strip()
    for section in sections:
        if section.lower() not in bodies:
            problems.append(f"PR draft has no '{section}' section")
        elif not bodies[section.lower()].strip("- \n"):
            problems.append(f"PR draft section '{section}' is empty")
    if re.search(r"(?mi)^\s*(fixes|closes|related to)\s*:?\s*#(?!\d)", text):
        problems.append("PR draft has no issue number; file the issue first")
    # Bracketed prose is a template hint, unless it is a link, a checkbox or a footnote.
    if re.search(r"\[(?![ xX]\])[^\]\[\n]{12,}\](?![(\[:])", text) or re.search(r"<(you|your-fork|upstream-org|project)>", text):
        problems.append("PR draft still has template placeholders")
    return problems


BUILT_REF = "refs/workbench/candidate"  # What the last build made, to notice commits added by hand.
STATUS_BEGIN = "<!-- workbench check: begin, generated -->"
STATUS_END = "<!-- workbench check: end -->"


@dataclass(frozen=True)
class Outdated:
    """A patch that has an older version of commits of another one."""
    other: str
    step: str
    stops: bool  # With a conflict.
    compare: str  # The command that shows both versions, if the older one has something that the newer one lacks.


class Workbench:
    """One method for each command. The branches of the model move through move_branch alone. For
    integration, candidate and the release branch, sync, build and release run the gates on the new commit first."""

    def __init__(self, git: Git, config: Config) -> None:
        self.git = git
        self.config = config
        common = Path(git.out("rev-parse", "--path-format=absolute", "--git-common-dir"))
        cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
        key = hashlib.sha256(os.fsencode(common)).hexdigest()[:8]
        name = common.parent.name if common.name == ".git" else common.name
        self.cache = cache / "fork-workbench" / f"{name}-{key}"

    @classmethod
    def open(cls, start: Path, operation: str) -> "Workbench":
        found = Git(start).run("rev-parse", "--show-toplevel", check=False)
        if found.returncode != 0:
            raise WorkbenchError(f"{start} is not inside a Git working tree")
        root = Path(found.stdout.rstrip("\n"))
        refuse_shallow(Git(root))
        path = root / CONFIG_NAME
        if not path.is_file():
            raise WorkbenchError(
                f"{path} not found. The workbench is on integration and develop, not on a patch branch: "
                f"git switch develop. A fork without these branches has to be set up first: docs/fork/walkthrough.md, step 2."
            )
        config = parse_config(path.read_text(encoding="utf-8"))
        if root.match(f"fork-workbench/*/{operation}"):
            # Called from the worktree of the waiting merge, which this command deletes at the end.
            root = Path(Git(root).paths("worktree", "list", "--porcelain", "-z")[0].removeprefix("worktree "))
        return cls(Git(root), config)

    # ── Branches and worktrees ──

    def find(self, name: str) -> str | None:
        """A branch, or its copy on origin when this clone has no local one."""
        return self.git.branch(name) or self.git.commit(f"refs/remotes/{self.config.origin_remote}/{name}")

    def local(self, name: str) -> str | None:
        """Like find, and creates the local branch, as a fresh CI clone has only one."""
        sha = self.find(name)
        if sha and self.git.branch(name) is None:
            self.git.run("branch", "--no-track", name, sha)
        return sha

    def require(self, name: str) -> str:
        sha = self.local(name)
        if sha is None:
            raise WorkbenchError(f"branch {name!r} does not exist here or on {self.config.origin_remote}")
        return sha

    def require_current(self, name: str) -> None:
        """Before slow gates run for a push, make sure that the push can succeed."""
        origin = self.config.origin_remote
        if self.git.run("ls-remote", "--exit-code", origin, f"refs/heads/{name}", check=False).returncode == 2:
            return  # Not published yet.
        self.git.run("fetch", "--quiet", "--no-tags", origin, f"refs/heads/{name}")
        behind = self.git.count("FETCH_HEAD", f"^refs/heads/{name}")
        if behind:
            raise WorkbenchError(
                f"{origin} has {plural(behind, 'commit')} on {name} that this clone lacks. Update {name} first."
            )

    def checkout_of(self, branch: str) -> Git | None:
        """The worktree that has the branch checked out, if any."""
        path = None
        for item in self.git.paths("worktree", "list", "--porcelain", "-z"):
            if item.startswith("worktree "):
                path = item.removeprefix("worktree ")
            elif item == f"branch refs/heads/{branch}" and path:
                return Git(Path(path))
        return None

    def move_branch(self, branch: str, new: str, old: str | None) -> None:
        """Point a branch at a commit. Fails if the branch is no longer at `old`, or if
        a checkout of it has uncommitted changes that the move would overwrite."""
        if new == old:
            return
        holder = self.checkout_of(branch)
        if holder is None:
            self.git.run("update-ref", "-m", "workbench", f"refs/heads/{branch}", new, old or "")
            return
        if not holder.root.is_dir():
            raise WorkbenchError(
                f"{branch} is checked out in {holder.root}, which is missing. If it was deleted, run 'git worktree prune'."
            )
        if self.git.branch(branch) != old:
            raise WorkbenchError(f"{branch} moved while this command was running; run it again")
        # Unlike 'reset --keep', this keeps what is staged, and never replaces an ignored file.
        result = holder.run(
            "switch", "--quiet", "--no-overwrite-ignore", "--no-track", "-C", branch, new, check=False, quiet_hooks=True,
        )
        if result.returncode != 0:
            raise WorkbenchError(
                f"{branch} is checked out in {holder.root} with changes that this would overwrite. "
                f"Commit, stash or move them first.\n{result.stderr.strip()}"
            )

    def drop_worktree(self, path: Path) -> None:
        """Delete a worktree of this tool in whatever state it is. Not with 'git worktree prune',
        which also forgets worktrees of the user on a disk that is not mounted at the moment."""
        command = ("worktree", "remove", "--force", "--force", str(path))  # Twice: also one that is locked.
        self.git.run(*command, check=False)
        shutil.rmtree(path, ignore_errors=True)
        self.git.run(*command, check=False)  # Git refuses the first time if the folder was damaged.
        if path.exists():
            warn(f"could not delete all of {path}")

    @contextlib.contextmanager
    def temporary_checkout(self, commit: str) -> Iterator[Git]:
        self.cache.mkdir(parents=True, exist_ok=True)
        path = Path(tempfile.mkdtemp(prefix="tmp-", dir=self.cache))
        try:
            self.git.run("worktree", "add", "--quiet", "--detach", str(path), commit, quiet_hooks=True)
            yield Git(path)
        finally:
            self.drop_worktree(path)

    @contextlib.contextmanager
    def only_one(self, operation: str) -> Iterator[None]:
        """Keep a second run away from the worktree of the first. The system drops the lock
        when the process ends, however it ends, so none is ever left behind."""
        self.cache.mkdir(parents=True, exist_ok=True)
        with open(self.cache / f"{operation}.lock", "w") as lock:
            if fcntl:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise WorkbenchError(f"another {operation} is running in this repository; wait for it or stop it") from None
            yield

    # ── Gates ──

    def check_gate_names(self, skip: Sequence[str]) -> None:
        if not self.config.gates:
            raise WorkbenchError(
                f"no gates are configured, so nothing would be checked. Add [[gate]] sections to {CONFIG_NAME}."
            )
        unknown = set(skip) - {g.name for g in self.config.gates}
        if unknown:
            raise WorkbenchError(f"--skip names no configured gate: {', '.join(sorted(unknown))}")

    def run_gates(self, commit: str, skip: Sequence[str] = (), stop_after: str | None = None) -> GateReport:
        """Run the gates in a clean checkout of a commit, stopping at the first blocking failure.

        Never in the user's worktree: a gate that checks out another branch there would move it.
        A waiting merge is checked in its own worktree, by check_staged."""
        report = GateReport()
        with self.temporary_checkout(commit) as tree:
            self.run_gates_in(tree, report, skip, stop_after)
        return report

    def run_gates_in(
        self, tree: Git, report: GateReport, skip: Sequence[str], stop_after: str | None
    ) -> None:
        checked = tree.out("rev-parse", "HEAD")
        for gate in self.config.gates:
            if gate.name in skip:
                say(f"-- gate {gate.name}: SKIPPED")
                report.skipped.append(gate.name)
                continue
            say(f"-- gate {gate.name}: {gate.run}")
            began = time.monotonic()
            problem = run_command(gate, tree.root, self.git.root)
            if changed := tree.tracked_changes():
                # A gate such as `npm install` that rewrites the lockfile would otherwise
                # pass on a tree that differs from the commit being promoted.
                problem = problem or "changed tracked files: " + ", ".join(c[3:] for c in changed[:5])
                tree.run("reset", "--hard", "--quiet", quiet_hooks=True)
            if tree.out("rev-parse", "HEAD") != checked or tree.tracked_changes():
                # What the gates checked and what would be promoted must be the same commit.
                say(f"-- gate {gate.name}: FAILED: it made or checked out another commit")
                report.failed = gate.name
                break
            took = f"{time.monotonic() - began:.1f}s"
            if problem is None:
                say(f"-- gate {gate.name}: passed in {took}")
                report.passed.append(gate.name)
            elif gate.blocking:
                say(f"-- gate {gate.name}: FAILED after {took}: {problem}")
                report.failed = gate.name
                break
            else:
                say(f"-- gate {gate.name}: failed after {took}, not blocking: {problem}")
                report.warned.append(gate.name)
            if gate.name == stop_after:
                break

    def check_staged(self, staged: "Staged", skip: Sequence[str] = (), stop_after: str | None = None) -> GateReport:
        """Run the gates on the waiting merge where it waits, so that a repair made there counts.

        Everything the gates leave in it is put back first: a file that was never added or a
        checked out branch would let a gate pass on what would not be promoted."""
        tree = staged.tree
        report = GateReport()
        head = self.git.commit(staged.branch)
        if head is None or tree.out("rev-parse", "HEAD") != head:
            raise WorkbenchError(f"{staged.path} is not on {staged.branch}; check that branch out there")
        tree.run("reset", "--hard", "--quiet", quiet_hooks=True)
        tree.run("clean", "-fdx", "--quiet", quiet_hooks=True)
        try:
            self.run_gates_in(tree, report, skip, stop_after)
        finally:
            # What is new here was made by a gate, and --continue would take it for a repair that was
            # not committed. Ignored files, such as a build directory, are no obstacle and stay.
            tree.run("clean", "-fdq", check=False, quiet_hooks=True)
        return report

    def gates(self, revision: str, skip: Sequence[str]) -> int:
        self.check_gate_names(skip)
        commit = self.git.commit(revision)
        if commit is None:
            raise WorkbenchError(f"{revision!r} is not a commit")
        say(f"Checking {self.git.short(commit)} in a clean checkout")
        report = self.run_gates(commit, skip)
        say(report.summary())
        return 1 if report.failed else 0

    # ── Sync ──

    def fetch_upstream(self) -> str:
        c = self.config
        if c.upstream_remote not in self.git.lines("remote"):
            raise WorkbenchError(f"remote {c.upstream_remote!r} does not exist: git remote add {c.upstream_remote} <url>")
        self.git.run(
            "fetch", "--quiet", "--no-tags", c.upstream_remote,
            f"+refs/heads/{c.upstream_branch}:{c.upstream_ref}",
        )
        return self.git.out("rev-parse", c.upstream_ref)

    def resolve_upstream(self, wanted: str | None) -> str:
        tip = self.fetch_upstream()
        if wanted is None:
            return tip
        remote = self.config.upstream_remote
        fetched = self.git.run("fetch", "--quiet", "--no-tags", remote, wanted, check=False)
        if fetched.returncode == 0:
            # Including a tag object, which the branch and commit refs of upstream do not hold.
            return self.git.out("rev-parse", "--verify", "--end-of-options", "FETCH_HEAD^{commit}")
        # A hash, or an expression such as main~1 that is relative to upstream's branch.
        # The fork has a main of its own, so only a commit that upstream's refs contain is accepted.
        commit = self.git.commit(f"{remote}/{wanted}") or self.git.commit(wanted)
        upstream_tip = self.git.out("rev-parse", remote) if commit else ""
        if commit is None or (
            self.git.run("merge-base", "--is-ancestor", commit, upstream_tip, check=False).returncode != 0
            and not self.git.lines("for-each-ref", "--contains", commit, f"refs/remotes/{remote}/")
        ):
            raise WorkbenchError(
                f"upstream has no branch, tag or commit {wanted!r}. Only upstream's own can be named: "
                f"a local branch would put the fork's commits on {self.config.branches.mirror}."
            )
        return commit

    def sync(self, args: argparse.Namespace) -> int:
        """Moves the mirror first and integration last. The mirror only says what upstream has, so it
        needs no gate, and a sync that stops leaves integration as it was."""
        c = self.config
        self.check_gate_names(args.skip)
        integration = self.require(c.branches.integration)
        staged = Staged(self, "sync", c.branches.integration)
        if args.abort:
            return staged.abort()
        if args.push:
            self.require_current(c.branches.integration)
        if args.resume:
            target = staged.resume(integration)
            # Either the repair needed it, or a crash came before the fork's version was put back.
            changed = self.changes_to_protected(integration, staged.branch)
            dropped = self.dropped_in_repair(integration, target, staged.branch)
            code = self.finish_sync(staged, integration, target, args)
            # After the output of the gates, where it is read.
            if changed:
                warn(f"this merge changes protected files of the fork: {', '.join(changed)}")
            if dropped:
                gone = [line for path in dropped for line in dropped[path]]
                shown = "".join(f"\n  {line}" for line in gone[:10]) + ("\n  ..." if len(gone) > 10 else "")
                warn(f"the conflict was settled with upstream's text alone, and the fork lost its own text in "
                     f"{', '.join(dropped)}:{shown}\nIf the fork still wants it, put it back: docs/fork/guide.md, 'Do fork-only work'")
            return code

        staged.require_unused()
        target = self.resolve_upstream(args.to)
        if args.checked and not self.git.is_ancestor(target, c.upstream_ref):
            # GitHub hands out commits of every fork under the address of the original project.
            raise WorkbenchError(f"{args.to} is not part of {c.upstream_remote}/{c.upstream_branch}")
        mirror = self.local(c.branches.mirror)
        # With --to, the mirror may already be past the target. It stays where it is then, as long
        # as upstream has everything on it.
        ahead = mirror is not None and self.git.is_ancestor(target, mirror)
        known = [target, f"--remotes={c.upstream_remote}"] if ahead else [target]
        extra = self.git.lines("log", "--format=%h %s", mirror, "--not", *known) if mirror else []
        if mirror and extra:
            listed = "".join(f"\n  {line}" for line in extra[:5]) + ("\n  ..." if len(extra) > 5 else "")
            text = (f"{c.branches.mirror} ({self.git.short(mirror)}) has {plural(len(extra), 'commit')} "
                    f"that upstream {self.git.short(target)} does not have:{listed}")
            if not args.allow_rewrite:
                raise WorkbenchError(
                    f"{text}\nEither upstream rewrote its history or something was committed to "
                    f"{c.branches.mirror}. Compare the two, then use --allow-rewrite to drop them."
                )
            say(f"--allow-rewrite moves the mirror back. {text}")
        if extra or not ahead:
            self.move_branch(c.branches.mirror, target, mirror)
        if self.git.is_ancestor(target, integration):
            say(f"{c.branches.integration} already contains upstream {self.git.short(target)}.")
            if args.push:
                self.push(c.branches.integration, None)
                return self.push_mirror()
            return 0

        count = self.git.count(target, f"^{integration}")
        say(f"Merging {plural(count, 'upstream commit')} up to {self.git.short(target)}")
        base = self.git.run("merge-base", integration, target, check=False).stdout.split()
        dropped = self.changes_to_protected(base[0], target) if base else []
        if dropped:
            say(f"Keeping the fork's version of protected files that upstream changed: {', '.join(dropped)}")
        subject = f"Merge upstream {self.git.short(target)} into {c.branches.integration}"
        conflicts = staged.merge(integration, target, subject, c.protected)
        if conflicts:
            raise WorkbenchError(staged.conflict_help(conflicts))
        return self.finish_sync(staged, integration, target, args)

    def changes_to_protected(self, old: str, new: str) -> list[str]:
        if not self.config.protected:
            return []  # Without a path, 'git diff' would name every file.
        return self.git.paths("diff", "--name-only", "-z", old, new, "--", *self.config.protected)

    def dropped_in_repair(self, integration: str, target: str, repaired: str) -> dict[str, list[str]]:
        """Files with a conflict that was settled with upstream's text alone, and the fork's lines that are gone."""
        def lines(revision: str, path: str) -> list[str]:  # Empty for a file that is not there.
            return self.git.run("cat-file", "blob", f"{revision}:{path}", check=False).stdout.splitlines()

        tree, conflicts = self.git.merge_tree(integration, target)
        dropped: dict[str, list[str]] = {}
        for path in dict.fromkeys(conflicts):
            ours, theirs, now = (lines(revision, path) for revision in (integration, target, repaired))
            if now == theirs:
                gone = [line for line in ours if line.strip() and line not in theirs]
            else:
                gone = []
                for old, new in re.findall(CONFLICT, "\n".join(lines(tree, path)) + "\n"):
                    own = [line for line in old.splitlines() if line.strip() and line not in new.splitlines()]
                    taken = new and f"\n{new}" in "\n" + "\n".join(now) + "\n"
                    if taken and not any(line in now for line in own):
                        gone += own
            if gone:
                dropped[path] = gone
        return dropped

    def finish_sync(self, staged: "Staged", integration: str, target: str, args: argparse.Namespace) -> int:
        c = self.config
        head = staged.require_head()
        if not args.allow_deletions:
            self.guard_deletions(staged, integration)
        if args.checked:
            # The gates ran on another machine, on a merge that anyone can repeat. This is the
            # repetition. Nothing that upstream's code could have changed there is used here.
            tree = staged.tree.out("rev-parse", "HEAD^{tree}")
            if tree != args.checked:
                staged.remove()
                raise WorkbenchError(
                    f"this merge gives {tree}, but the gates checked {args.checked}. Either {c.branches.integration} "
                    f"or {CONFIG_NAME} differs between the two, or the result was tampered with. Nothing was promoted."
                )
            report = GateReport(passed=["checked elsewhere"])
        else:
            report = self.check_staged(staged, args.skip)
        if report.failed:
            if not args.no_compare:
                self.explain_failure(report.failed, target, args.skip)
            raise WorkbenchError(staged.failure_help(report.failed))
        tag = None if report.skipped else self.known_good_name()
        staged.promote(head, integration, tag, f"Last known good\n\nUpstream: {target}\nGates {report.summary()}")
        say(f"{c.branches.integration} is now {self.git.short(head)} ({report.summary()})")
        if tag:
            say(f"Tagged {tag}")
        else:
            warn("no LKG tag was made, because a gate was skipped")
        if args.resume:
            say(f"Check your repair: 'git diff {self.git.short(target)} {c.branches.integration}' must show only what makes "
                "this fork yours, such as its name, and no code of a patch")
        say(f"To take it into {c.branches.develop}: git switch {c.branches.develop} && git merge --no-edit {c.branches.integration}")
        if args.push:
            self.push(c.branches.integration, tag)
            return self.push_mirror()
        return 0

    def guard_deletions(self, staged: "Staged", before: str) -> None:
        c = self.config
        deleted = staged.tree.paths("diff", "--name-only", "--diff-filter=D", "-M", "-z", before, "HEAD")
        total = len(self.git.paths("ls-tree", "-r", "--name-only", "-z", before))
        if len(deleted) > c.max_deleted_files or len(deleted) * 100 > c.max_deleted_percent * total:
            raise WorkbenchError(
                f"this merge deletes {len(deleted)} of {plural(total, 'file')}, more than {CONFIG_NAME} allows. "
                f"Nothing was promoted. Inspect {staged.path}, then accept it with "
                f"'{RUN} sync --continue --allow-deletions' or drop it with '{RUN} sync --abort'."
            )

    def explain_failure(self, gate: str, target: str, skip: Sequence[str]) -> None:
        """Run the failing gate on unmodified upstream, to say whose failure it is."""
        fork_only = [g.name for g in self.config.gates if g.fork_only]
        if gate in fork_only:
            say(f"RESULT: {gate} checks what only the fork has, so it is not compared with upstream. "
                "The update brought something that it rejects; its output above shows what to change.")
            return
        say(f"Running the gates on unmodified upstream {self.git.short(target)} for comparison")
        report = self.run_gates(target, [*skip, *fork_only], stop_after=gate)
        if report.failed == gate:
            say(f"RESULT: {gate} also fails on unmodified upstream, so upstream or the setup of this machine has a problem. "
                "Compare the two outputs: a failure that only the first one has comes from the fork.")
        elif report.failed:
            say(f"RESULT: upstream alone already fails at {report.failed}, so {gate} could not be compared.")
        else:
            say(f"RESULT: {gate} passes on unmodified upstream. The cause is in the fork's own changes.")

    def known_good_name(self) -> str:
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        tag, number = f"LKG-{stamp}", 1
        while self.git.commit(f"refs/tags/{tag}"):
            number += 1
            tag = f"LKG-{stamp}-{number}"
        return tag

    def push(self, branch: str, tag: str | None) -> None:
        refs = [f"refs/heads/{branch}"] + ([f"refs/tags/{tag}"] if tag else [])
        self.git.run("push", "--atomic", self.config.origin_remote, *refs)
        say(f"Pushed {branch}" + (f" and {tag}" if tag else ""))

    def require_published(self, name: str) -> None:
        """For --push with nothing to merge, so nothing was pushed by this command."""
        origin = self.config.origin_remote
        if self.git.out("ls-remote", origin, f"refs/heads/{name}").split()[:1] != [self.git.branch(name)]:
            raise WorkbenchError(
                f"{origin} does not have the current {name}, and it was not pushed, because there was nothing "
                f"to merge. Push it, and its tag, yourself: git push --atomic {origin} {name} <tag>"
            )

    def push_mirror(self) -> int:
        """Patches start from the published mirror, so it has to follow. It is pushed on its
        own, because a token without the workflow permission may push only the rest."""
        mirror = self.config.branches.mirror
        result = self.git.run(
            "push", "--force-with-lease", self.config.origin_remote, f"refs/heads/{mirror}", check=False
        )
        if result.returncode == 0:
            say(f"Pushed {mirror}")
            return 0
        warn(f"{mirror} was NOT pushed, so the copy on {self.config.origin_remote} is stale:\n{result.stderr.strip()}")
        return 1

    # ── Patches ──

    def patch_branches(self) -> dict[str, str]:
        """Patch branches and their commits. A local branch hides the one on origin."""
        settings = self.config.patches
        found: dict[str, str] = {}
        for prefix in (f"refs/remotes/{self.config.origin_remote}/", "refs/heads/"):
            for row in self.git.lines("for-each-ref", "--format=%(objectname) %(refname)", prefix):
                sha, ref = row.split(" ", 1)
                name = ref.removeprefix(prefix)
                wanted = any(fnmatch.fnmatchcase(name, p) for p in settings.branches)
                # Git would read a name that starts with a dash as an option.
                if wanted and not name.startswith("-") and not any(fnmatch.fnmatchcase(name, p) for p in settings.ignore):
                    found[name] = sha
        missing = [name for name in settings.order if name not in found]
        if missing:
            raise WorkbenchError(f"[patches] order names no patch branch: {', '.join(missing)}")
        names = [*settings.order, *sorted(set(found) - set(settings.order))]
        return {name: found[name] for name in names}

    def draft_path(self, kind: str, branch: str) -> str:
        return f"{self.config.patches.drafts}/{kind}-drafts/{branch.replace('/', '-')}.md"

    def draft(self, kind: str, branch: str) -> str | None:
        """The text of a draft, from the checkout or else from develop."""
        path = self.draft_path(kind, branch)
        file = self.git.root / path
        if file.is_file():
            return file.read_text(encoding="utf-8", errors="replace")
        develop = self.find(self.config.branches.develop)
        stored = self.git.run("show", f"{develop}:{path}", check=False) if develop else None
        return stored.stdout.replace("\r\n", "\n") if stored and stored.returncode == 0 else None

    def inspect(self, branch: str, commit: str, upstream: str) -> Patch:
        """The state of one patch against upstream. It merges in memory, and touches no branch or file."""
        git, settings = self.git, self.config.patches
        patch = Patch(branch, commit, commits=git.count("--no-merges", commit, f"^{upstream}"))
        texts = {kind: self.draft(kind, branch) for kind in ("issue", "pr")}
        patch.drafts = "+".join(kind for kind, text in texts.items() if text) or "none"
        base = git.run("merge-base", upstream, commit, check=False).stdout.split()
        if not base:
            patch.state = "conflicts"
            patch.problems.append("shares no history with upstream")
            return patch
        if git.is_ancestor(commit, upstream):
            if commit in git.lines("rev-list", "--first-parent", upstream):
                patch.state = "empty"
                patch.problems.append("has no commits of its own")
            else:
                patch.state, patch.landed_note = "landed", "upstream merged it; unless it was reverted, the branch can go"
            return patch

        tree, patch.conflicts = git.merge_tree(upstream, commit)
        # A squashed or rebased pull request leaves other hashes behind, so compare content.
        present = [line.startswith("-") for line in git.lines("cherry", upstream, commit)]
        taken = bool(present) and all(present)
        if (not patch.conflicts and tree == git.out("rev-parse", f"{upstream}^{{tree}}")) or git.holds(base[0], commit, upstream):
            patch.conflicts = []
            patch.state, patch.landed_note = "landed", "upstream has it; the branch can go"
            return patch
        if patch.conflicts and taken:
            patch.state, patch.conflicts = "landed", []
            patch.landed_note = "upstream took it and then changed the same lines; compare before you delete the branch"
            return patch
        if patch.conflicts:
            patch.state = "conflicts"
        if taken:
            # Merging it again would change upstream, so upstream no longer has all of it.
            patch.problems.append("upstream took it and then reverted it, at least in part")
        elif any(present):
            patch.problems.append(f"{sum(present)} of {plural(len(present), 'commit')} already upstream")
        patch.in_develop = self.in_develop(commit)

        integration = self.find(self.config.branches.integration)
        if integration:
            foreign = git.count(commit, f"^{upstream}") - git.count(commit, f"^{upstream}", f"^{integration}")
            if self.taken_back(integration, commit):
                patch.problems.append(
                    f"{self.config.branches.integration} merged it and took it out again, so no build adds it: {self.renewal(branch)}"
                )
            elif self.adds_nothing(integration, commit):
                patch.problems.append(f"is in {self.config.branches.integration} too")
            elif foreign:
                patch.problems.append(f"contains {plural(foreign, 'commit')} of fork history")
        if patch.commits > settings.max_commits:
            patch.problems.append(f"more than {plural(settings.max_commits, 'commit')}")
        if git.count("--merges", commit, f"^{upstream}"):
            patch.problems.append("contains merge commits")
        if self.config.protected:
            touched = git.paths("diff", "--name-only", "-z", base[0], commit, "--", *self.config.protected)
            if touched:
                patch.problems.append(f"changes protected files: {', '.join(touched[:3])}")
        if "leftover conflict marker" in git.run("diff", "--check", base[0], commit, check=False).stdout:
            patch.problems.append("contains conflict markers")
        if settings.forbidden:
            diff = git.out("diff", "--no-ext-diff", "--no-color", base[0], commit)
            added = [line[1:] for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++ ")]
            text = "\n".join([*added, git.out("log", "--format=%B", commit, f"^{upstream}")])
            hits = [pattern for pattern in settings.forbidden if re.search(pattern, text)]
            if hits:
                patch.problems.append(f"contains forbidden text: {', '.join(hits)}")
        return patch

    def adds_nothing(self, target: str, commit: str) -> bool:
        """Whether merging the commit would leave the content of the target as it is."""
        tree, conflicts = self.git.merge_tree(target, commit)
        same = not conflicts and tree == self.git.out("rev-parse", f"{target}^{{tree}}")
        return same and not self.taken_back(target, commit)

    def as_new(self, commit: str) -> str:
        """The change of a patch branch as one commit that nobody has merged yet."""
        mirror = self.find(self.config.branches.mirror) or self.config.upstream_ref
        base = self.git.out("merge-base", mirror, commit)
        return self.git.commit_tree(f"{commit}^{{tree}}", base)

    def taken_back(self, target: str, commit: str) -> bool:
        """Whether the target merged the commit, or commits before it, and then reverted them. Git will not merge them again."""
        mirror = self.find(self.config.branches.mirror) or self.config.upstream_ref
        if self.git.count(commit, f"^{mirror}") == self.git.count(commit, f"^{mirror}", f"^{target}"):
            return False
        now, conflicts = self.git.merge_tree(target, commit)
        new, more = self.git.merge_tree(target, self.as_new(commit))
        return not conflicts and not more and now != new

    def renewal(self, name: str) -> str:
        # 'git rebase' does not find a branch that only origin has, and 'git switch' makes a local one.
        switch = "" if self.git.branch(name) else f"git switch {shlex.quote(name)} && "
        return f"{switch}git rebase --force-rebase {self.config.branches.mirror} {shlex.quote(name)}"

    def alike(self, one: str, other: str) -> bool:
        """Whether two commits change something in the same way. Two halves of a split commit have the same author, date and subject, and do not."""
        def changes(sha: str, path: str) -> collections.Counter[str]:
            return collections.Counter({row: many for row, many in self.git.counted(f"{sha}^", sha, path).items() if len(row.strip()) > 4})

        paths = [set(self.git.paths("diff", "--no-renames", "--name-only", "-z", f"{sha}^", sha)) for sha in (one, other)]
        return one == other or any(changes(one, path) & changes(other, path) for path in paths[0] & paths[1])

    def superseded(self, start: str, old: str, commit: str, other: str, newer: str) -> bool:
        """Whether nothing is lost if a patch swaps its version of some commits for the one in another branch."""
        git = self.git
        # The other branch was here itself before somebody amended or rebased it.
        ref = f"refs/heads/{other}" if git.branch(other) else f"refs/remotes/{self.config.origin_remote}/{other}"
        before = git.run("merge-base", "--fork-point", ref, commit, check=False).stdout.strip()
        if before and git.is_ancestor(old, before):
            return True
        for path in git.paths("diff", "--no-renames", "--name-only", "-z", start, old):
            mine, theirs = (git.run("show", f"{sha}:{path}", check=False).stdout.split("\n") for sha in (old, newer))
            rows = git.counted(start, old, path)
            modes = [git.mode(sha, path) for sha in (start, old, newer)]
            if modes[1] not in (modes[0], modes[2]) or (not rows and mine != theirs) or any(
                    row[1:].strip() and (row[1:] not in theirs if row[0] == "+" else theirs.count(row[1:]) > mine.count(row[1:])) for row in rows):
                return False
        return True

    def outdated(self, patches: dict[str, str]) -> dict[str, Outdated]:
        """Patches that build on an older version of another one, and only where a merge of both goes wrong without a conflict.

        For each, what puts it on the newer version."""
        git, mirror = self.git, self.find(self.config.branches.mirror) or self.config.upstream_ref
        integration = self.find(self.config.branches.integration)
        beyond = ("--not", mirror, *([ref] if (ref := git.commit(self.config.upstream_ref)) else []))
        own = {name: [row.split(" ", 1) for row in git.lines("log", "--no-merges", "--reverse", "--format=%H %at %ae %s", commit, *beyond)]
               for name, commit in patches.items()}
        shas = {name: {key: sha for sha, key in rows} for name, rows in own.items()}
        found: dict[str, Outdated] = {}
        for name, commit in patches.items():
            for other, newer in patches.items():
                shared = [sha for sha, _ in itertools.takewhile(lambda row, known=shas[other]: row[1] in known and self.alike(row[0], known[row[1]]), own[name])]
                if other == name or other in found or not shared or git.is_ancestor(shared[-1], newer):
                    continue
                # The older version starts from older code of upstream, or was committed earlier.
                start, start_of_newer = git.out("merge-base", mirror, commit), git.out("merge-base", mirror, newer)
                if start == start_of_newer:
                    last = dict(own[name])[shared[-1]]
                    mine, *theirs = (int(git.out("log", "-1", "--format=%ct", sha)) for sha in (shared[-1], *(sha for sha, key in own[other] if key == last)))
                    if mine >= max(theirs):
                        continue
                elif not git.is_ancestor(start, start_of_newer):
                    continue
                base = newer  # As in a build: on top of integration, if that works.
                if integration:
                    tree, conflicts = git.merge_tree(integration, newer)
                    base = newer if conflicts else git.commit_tree(tree, integration, newer)
                merged, conflicts = git.merge_tree(base, commit)
                right, more = git.carry(shared[-1], commit, base)
                if conflicts or merged == right or (more and name in found):
                    continue
                switch = "" if git.branch(name) else f"git switch {shlex.quote(name)} && "
                old = [git.short(sha) for sha in (shared[0], shared[-1])]
                new = [git.short(shas[other][dict(own[name])[sha]]) for sha in (shared[0], shared[-1])]
                step = f"{switch}git rebase --onto {new[1]} {old[1]} {shlex.quote(name)}" + ("  # stops with CONFLICT" if more else "")
                compare = "" if self.superseded(f"{shared[0]}^", shared[-1], commit, other, newer) else (
                    f"git --no-pager range-diff --creation-factor=999 {old[0]}^..{old[1]} {new[0]}^..{new[1]}")
                found[name] = Outdated(other, step, bool(more), compare)
                if not more:
                    break
        return found

    def in_develop(self, commit: str) -> str:
        develop = self.find(self.config.branches.develop)
        if develop is None:
            return "?"
        upstream = self.git.commit(self.config.upstream_ref) or self.config.branches.mirror
        base = self.git.run("merge-base", upstream, commit, check=False).stdout.strip()
        if base and not self.git.is_ancestor(base, develop):
            # The patch started from a newer upstream than develop has. That update is not part of the patch.
            tree, conflicts = self.git.merge_tree(develop, base)
            if not conflicts:
                develop = self.git.commit_tree(tree, develop, base)
        if self.adds_nothing(develop, commit) or (base and self.git.holds(base, commit, develop)):
            return "yes"
        if not self.git.merge_tree(develop, commit)[1]:
            return "no"  # Also a patch that develop took and then reverted.
        picked = all(line.startswith("-") for line in self.git.lines("cherry", develop, commit))
        return "yes" if picked else "differs"

    def check(self, args: argparse.Namespace) -> int:
        found = self.patch_branches()
        unknown = [name for name in args.branch if name not in found]
        if unknown:
            raise WorkbenchError(f"not a patch branch: {', '.join(unknown)}")
        if args.ready:
            self.check_gate_names([])
            if all(gate.fork_only for gate in self.config.gates):
                raise WorkbenchError("every gate is fork_only, so nothing would be checked on upstream plus the patch")
        upstream = self.fetch_upstream()
        with ThreadPoolExecutor(min(8, os.cpu_count() or 1)) as pool:  # Read-only, so safe side by side.
            patches = list(pool.map(lambda name: self.inspect(name, found[name], upstream), args.branch or found))
        if args.ready:
            for patch in patches:
                self.check_ready(patch, upstream)
        if args.json:
            say(json.dumps({"upstream": upstream, "patches": [asdict(p) for p in patches]}, indent=2))
        elif patches:
            say(patch_table(patches))
        else:
            say("There are no patch branches.")
        if args.write:
            self.write_status(patches, upstream)
        bad = sum(patch.needs_work for patch in patches)
        if not args.json:
            say(f"\n{len(patches)} checked against upstream {self.git.short(upstream)}: {bad} need work.")
        return 1 if bad else 0

    def check_ready(self, patch: Patch, upstream: str) -> None:
        """The last check before a person files the patch: drafts complete, gates pass."""
        if patch.state in ("landed", "empty"):
            return
        if not self.draft("issue", patch.branch):
            patch.problems.append(f"no issue draft {self.draft_path('issue', patch.branch)}")
        text = self.draft("pr", patch.branch)
        patch.problems += draft_problems(text, self.config.patches.pr_sections) if text else [
            f"no PR draft {self.draft_path('pr', patch.branch)}"
        ]
        if patch.state == "conflicts":
            return
        say(f"Running the gates on upstream plus {patch.branch}")
        with self.temporary_checkout(upstream) as tree:
            if not self.git.is_ancestor(upstream, patch.commit):
                merge_commit(tree, upstream, patch.commit, f"Merge {patch.branch}")
            else:
                tree.run("checkout", "--quiet", "--detach", patch.commit, quiet_hooks=True)
            merged = tree.out("rev-parse", "HEAD")
        report = self.run_gates(merged, [gate.name for gate in self.config.gates if gate.fork_only])
        if report.failed:
            patch.problems.append(f"gate {report.failed} fails on upstream plus this branch")

    def write_status(self, patches: Sequence[Patch], upstream: str) -> None:
        path = self.git.root / self.config.patches.drafts / "pr-status.md"
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
        before, begin, rest = text.partition(STATUS_BEGIN)
        _, end, after = rest.partition(STATUS_END)
        if not begin or not end:
            raise WorkbenchError(f"{path} needs these two lines around the generated table:\n{STATUS_BEGIN}\n{STATUS_END}")
        table = patch_table(patches) if patches else "No patch branches."
        body = f"\nUpstream `{self.git.short(upstream)}`\n\n{table}\n"
        path.write_text(f"{before}{begin}{body}{end}{after}", encoding="utf-8")
        say(f"Wrote {path}")

    # ── Build ──

    def build(self, args: argparse.Namespace) -> int:
        """Starts from integration every time. A patch that does not fit is left out and named, and the
        exit status is then 1, although candidate has moved to what did fit."""
        b = self.config.branches
        staged = Staged(self, "build", b.candidate)
        if args.abort:
            return staged.abort()
        self.check_gate_names(args.skip)
        if staged.exists():
            # Left by --resolve. The resolution is recorded, so the work here is repeated.
            if staged.path.is_dir() and staged.tree.uncommitted():
                raise WorkbenchError(f"{staged.path} has uncommitted work. Commit it there, or drop it with '{RUN} build --abort'.")
            say(f"Starting again. Only the conflict resolution is reused from {self.git.short(staged.branch)}, "
                f"the last commit in {staged.path}.")
            staged.remove()
        base = self.require(b.integration)
        old = self.git.branch(b.candidate)
        if old and old != self.git.commit(BUILT_REF):
            raise WorkbenchError(
                f"{b.candidate} has commits that 'build' did not make. Move them to a branch of their own, "
                f"then delete {b.candidate}: git branch -m {b.candidate} <new name>"
            )
        mirror = self.find(b.mirror) or self.config.upstream_ref
        merged: list[tuple[str, str, str]] = []  # Branch, its commit, and the merge of it.
        left_out: list[str] = []
        conflicting = False
        staged.start(base)
        try:
            patches = self.patch_branches()
            outdated = self.outdated(patches)
            for name, commit in patches.items():
                if name in outdated:
                    left_out.append(name)
                    reason = outdated[name]
                    say(f"  LEFT OUT: {name}, it has another version of a commit of {reason.other}. 'status' shows both" if reason.compare else
                        f"  LEFT OUT: {name}, it builds on an older version of {reason.other}. Renew it: {reason.step}")
                    continue
                if self.taken_back(base, commit):
                    left_out.append(name)
                    say(f"  LEFT OUT: {name}, {b.integration} merged it and took it out again. Renew it: {self.renewal(name)}")
                    continue
                head = staged.tree.out("rev-parse", "HEAD")
                if self.git.is_ancestor(commit, head) or self.git.holds(self.git.out("merge-base", mirror, commit), commit, head):
                    say(f"  has nothing to add: {name}")
                    continue
                conflicts = merge_commit(staged.tree, base, commit, f"Merge {name}", self.config.protected)
                if conflicts and args.resolve:
                    raise StoppedForUser(
                        f"{name} conflicts in: {', '.join(conflicts)}\nResolve and commit in {staged.path}, "
                        f"then run '{RUN} build' again. The resolution is recorded and will be reused."
                    )
                if conflicts:
                    staged.tree.run("reset", "--hard", "--quiet", quiet_hooks=True)
                    left_out.append(name)
                    conflicting = True
                    say(f"  LEFT OUT: {name}, {self.conflict_cause(base, commit, merged)}")
                    continue
                merged.append((name, commit, staged.tree.out("rev-parse", "HEAD")))
                say(f"  merged: {name}")
            head = staged.require_head()
            report = self.check_staged(staged, args.skip)
            if report.failed:
                if not args.no_compare:
                    self.find_breaking_patch(base, merged, report.failed, args.skip)
                raise WorkbenchError(f"gate {report.failed} failed. {b.candidate} was not touched.")
            self.move_branch(b.candidate, head, old)
            self.git.run("update-ref", BUILT_REF, head)
        except StoppedForUser:
            raise
        except BaseException:
            staged.remove()
            raise
        staged.remove()
        say(f"{b.candidate} is now {self.git.short(head)}: {b.integration} plus {len(merged)} patches ({report.summary()})")
        self.report_drift(head)
        if left_out:
            settle = (
                f". Settle the conflict for this fork alone, and leave the patch branch as it is:\n  1. {RUN} build --resolve\n"
                "  2. in the folder that it names, edit the files so that both changes are in, 'git add' them, and 'git commit --no-edit'. "
                f"If {b.develop} has settled the same conflict before, 'git show {b.develop}:<file>' has the result\n"
                f"  3. {RUN} build"
            ) if conflicting else ""
            warn(f"the build is incomplete, these patches were left out: {', '.join(left_out)}{settle}")
        return 1 if left_out else 0

    def conflict_cause(self, base: str, commit: str, merged: Sequence[tuple[str, str, str]]) -> str:
        if self.git.merge_tree(base, commit)[1]:
            return f"conflicts with {self.config.branches.integration}"
        rivals = [name for name, other, _ in merged if self.git.merge_tree(other, commit)[1]]
        return "conflicts with " + (", ".join(rivals) or "the patches before it, taken together")

    def find_breaking_patch(
        self, base: str, merged: Sequence[tuple[str, str, str]], gate: str, skip: Sequence[str]
    ) -> None:
        """Bisect the merges for the first one after which the gates fail."""
        steps = [(self.config.branches.integration, base), *((name, merge) for name, _, merge in merged)]

        def fails(index: int) -> bool:
            say(f"Bisecting: up to {steps[index][0]}")
            return self.run_gates(steps[index][1], skip, stop_after=gate).failed is not None

        if fails(0):
            say(f"RESULT: {steps[0][0]} fails without any patch.")
            return
        good, bad = 0, len(steps) - 1
        while bad - good > 1:
            middle = (good + bad) // 2
            good, bad = (good, middle) if fails(middle) else (middle, bad)
        say(f"RESULT: the gates pass up to {steps[good][0]} and fail once {steps[bad][0]} is merged.")

    def report_drift(self, candidate: str) -> None:
        develop = self.config.branches.develop
        commit = self.find(develop)
        if commit is None:
            return
        name = self.config.branches.candidate
        changed = self.git.paths("diff", "--name-only", "-z", candidate, commit)
        if changed:
            say(f"{develop} differs from it in {plural(len(changed), 'file')}: work that is in no patch branch, or a "
                f"patch that is missing or outdated on one side. See: git diff {name} {develop}")
        else:
            say(f"{develop} has the same content.")

    # ── Release ──

    def release(self, args: argparse.Namespace) -> int:
        """Has no way to skip a gate, on purpose."""
        b = self.config.branches
        staged = Staged(self, "release", b.release)
        if args.abort:
            return staged.abort()
        self.check_gate_names([])
        tag = args.tag or datetime.now(UTC).strftime("v%Y.%m.%d")
        self.git.run("check-ref-format", f"refs/tags/{tag}")
        if self.git.commit(f"refs/tags/{tag}"):
            raise WorkbenchError(f"tag {tag} already exists; choose another one with --tag")
        base = self.local(b.release)
        if base is None:
            raise WorkbenchError(
                f"branch {b.release!r} does not exist here or on {self.config.origin_remote}. "
                f"Before the first release, create it: git branch {b.release} {b.mirror}"
            )
        if args.push:
            self.require_current(b.release)
        if args.resume:
            staged.resume(base)
        else:
            staged.require_unused()
            develop = self.require(b.develop)
            if self.git.is_ancestor(develop, base):
                say(f"{b.release} already contains {b.develop}.")
                if args.push:
                    self.require_published(b.release)
                return 0
            problem = Repairs(self).merged_by_hand()
            if problem:
                raise WorkbenchError(str(problem))
            conflicts = staged.merge(base, develop, f"Release {tag}", ())
            if conflicts:
                raise WorkbenchError(staged.conflict_help(conflicts))
        # The merge result is what is published, so that is what is checked, not develop.
        head = staged.require_head()
        report = self.check_staged(staged)
        if report.failed:
            raise WorkbenchError(staged.failure_help(report.failed))
        staged.promote(head, base, tag, f"Release {tag}\n\nGates {report.summary()}")
        say(f"{b.release} is now {self.git.short(head)}, tagged {tag} ({report.summary()})")
        if args.push:
            self.push(b.release, tag)
        return 0

    # ── Rollback ──

    def known_good(self) -> list[tuple[str, str]]:
        """LKG tags with their commits, newest first by the time they were made."""
        rows = self.git.lines(
            "for-each-ref", "--sort=-refname", "--sort=-creatordate",
            "--format=%(refname:short) %(if)%(*objectname)%(then)%(*objectname)%(else)%(objectname)%(end)",
            "refs/tags/LKG-*",
        )
        return [(name, sha) for name, sha in (row.split(" ") for row in rows)]

    def rollback(self, args: argparse.Namespace) -> int:
        """Takes commits away from integration. It refuses once develop has them, as moving integration
        alone would not undo anything there."""
        name = self.config.branches.integration
        current, mirror = self.require(name), self.config.branches.mirror
        # A clone that only pulled integration has an old mirror, so look at every copy of upstream.
        refs = (f"refs/heads/{mirror}", f"refs/remotes/{self.config.origin_remote}/{mirror}", self.config.upstream_ref)
        copies = [commit for ref in refs if (commit := self.git.commit(ref))]
        if not copies:
            raise WorkbenchError(f"branch {mirror!r} does not exist here or on {self.config.origin_remote}")
        # `git fetch upstream` brings upstream's tags along, and upstream can name one LKG-*.
        # What a sync tags is never a commit of upstream.
        tags = [(t, s) for t, s in self.known_good() if not any(self.git.is_ancestor(s, copy) for copy in copies)]
        if args.list:
            for tag, sha in tags:
                say(f"{tag}  {self.git.out('log', '-1', '--format=%h %cs %s', sha)}")
            return 0
        if args.tag:
            chosen = next(((t, s) for t, s in tags if t == args.tag), None)
            if chosen is None:
                raise WorkbenchError(f"there is no tag {args.tag!r}; see '{RUN} rollback --list'")
            if not self.git.is_ancestor(chosen[1], current):
                raise WorkbenchError(f"{args.tag} is not in the history of {name}, so going there is not a rollback")
        else:
            # Undo the newest sync, also when the fork has committed since: skip tags that hold the
            # same upstream commits. Then take the nearest in the history, as names and dates can mislead.
            upstream = self.git.out("merge-base", current, *copies)
            earlier = [
                (t, s) for t, s in tags
                if self.git.is_ancestor(s, current) and not self.git.is_ancestor(upstream, s)
            ]
            if not earlier:
                raise WorkbenchError(
                    f"no LKG tag is older than the current {name}. To undo the first sync, find the commit before it "
                    f"with 'git log --first-parent {name}', then run 'git tag LKG-start <commit>' and "
                    f"'{RUN} rollback --tag LKG-start'."
                )
            chosen = min(earlier, key=lambda pair: self.git.count(current, f"^{pair[1]}"))
        tag, target = chosen
        develop = self.find(self.config.branches.develop)
        merges = [
            row.split() for row in self.git.lines("rev-list", "--first-parent", "--merges", "--parents", current, f"^{target}")
        ]
        updates = [m[0] for m in merges if any(self.git.is_ancestor(m[2], copy) for copy in copies)]
        if develop and any(self.git.is_ancestor(merge, develop) for merge in updates):
            hashes = " ".join(self.git.short(merge) for merge in updates)
            raise WorkbenchError(
                f"{self.config.branches.develop} has this update already, so moving {name} back would not undo it. Revert it instead:\n"
                f"  1. git switch {name} && git revert --no-edit -m 1 {hashes}\n"
                f"  2. git switch {self.config.branches.develop} && git merge --no-edit {name}"
            )
        say(f"{name}: {self.git.out('log', '-1', '--format=%h %s', current)}")
        say(f"  to {tag}: {self.git.out('log', '-1', '--format=%h %s', target)}")
        say(f"  removes {plural(self.git.count(current, f'^{target}'), 'commit')}")
        own = self.git.lines("log", "--reverse", "--no-merges", "--format=%h %s", current, *[f"^{c}" for c in (target, *copies)])
        if own:
            say("  among them these of the fork:\n    " + "\n    ".join(own))
        if not args.yes:
            if not sys.stdin.isatty():
                raise WorkbenchError("add --yes to confirm when there is no terminal")
            if input("Type 'yes' to continue: ") != "yes":
                say("Nothing was changed.")
                return 1
        self.move_branch(name, target, current)
        say(f"{name} is now at {tag}. To undo: git switch {name} && git reset --keep {self.git.short(current)}")
        if own:
            say(f"To keep the fork's commits: git switch {name} && git cherry-pick {' '.join(line.split()[0] for line in own)}")
        say(f"To publish: git push --force-with-lease {self.config.origin_remote} {name}")
        say("The next sync will merge the same upstream commits again. Add a gate that catches the problem first.")
        return 0

    # ── Status ──

    def status(self) -> int:
        b, c = self.config.branches, self.config
        steps = [
            (c.upstream_ref, f"{c.upstream_remote}/{c.upstream_branch}", b.integration),
            (f"refs/heads/{b.integration}", b.integration, b.develop),
            (f"refs/heads/{b.develop}", b.develop, b.release),
        ]
        for ref, label, target in steps:
            source, sink = self.git.commit(ref) or self.find(label), self.find(target)
            if source is None or sink is None:
                say(f"{label} -> {target}: {label if source is None else target} is not in this clone")
            else:
                say(f"{label} -> {target}: {plural(self.git.count(source, f'^{sink}'), 'commit')} waiting"
                    + (", as of the last fetch. 'check' and 'sync' look for new ones" if ref == c.upstream_ref else ""))
        tags = self.known_good()
        say(f"newest LKG: {tags[0][0] if tags else 'none'}")
        say(f"gates: {', '.join(g.name for g in c.gates) or 'NONE CONFIGURED'}")
        for operation, target in (("sync", b.integration), ("build", b.candidate), ("release", b.release)):
            staged = Staged(self, operation, target)
            if staged.exists():
                say(f"a {operation} is waiting in {staged.path}")
        # Agents run this command and skip the page that says it.
        say("To change something, start a new branch for each job, before the first edit:")
        say(f"  git switch -c fix/<name> {b.mirror}  # a bug fix or a feature")
        if self.find(b.release):
            say(f"  git switch -c hotfix/<name> {b.release}  # a fix for a released version, without the other work that is waiting")
        say(f"  git switch -c fork/<name> {b.integration}  # what only this fork wants, such as its name and README")
        say(f"How to go on from there: git show {b.develop}:docs/fork/README.md")
        return 0


@dataclass(frozen=True)
class Problem:
    """Something that careless work left behind, and the commands that put it right."""

    text: str
    steps: Sequence[str] = ()
    note: str = ""

    def __str__(self) -> str:
        steps = "".join(f"\n  {number}. {step}" for number, step in enumerate(self.steps, 1))
        return self.text + (f" To put it right:{steps}" if steps else "") + (f"\n{self.note}" if self.note else "")


class Repairs:
    """Finds what careless work left behind, in the order in which it has to be put right.

    The steps are worked out for the repository as it is now, so only one repair is shown at a time.
    What a branch holds is decided by content: Git's history does not say it after a cherry-pick or a revert."""

    REBASE = ("If a step stops with CONFLICT, edit the files so that both changes are in, 'git add' them, run "
              "'GIT_EDITOR=true git rebase --continue', and do the same step again.")

    def __init__(self, bench: Workbench) -> None:
        self.bench, self.git, self.config, self.b = bench, bench.git, bench.config, bench.config.branches
        # Local copies, as in a fresh clone the steps would name branches that only origin has.
        self.mirror, self.integration, self.develop, self.release = (
            bench.local(name) for name in (self.b.mirror, self.b.integration, self.b.develop, self.b.release))
        self.upstream = self.git.commit(self.config.upstream_ref) or self.mirror or ""

    def show(self) -> None:
        """The command itself has succeeded, and a failure in here must not make it look otherwise."""
        try:
            self.look()
        except WorkbenchError as error:
            warn(f"cannot tell whether careless work was left behind, because {error}")

    def look(self) -> None:
        if self.mirror is None or self.integration is None or self.develop is None:
            return
        for check in (self.unfinished, self.uncommitted, self.behind, self.on_mirror, self.merged_by_hand, self.waiting_revert, self.waiting_conflict,
                      self.twice, self.unchecked, self.moved, self.outdated, self.in_integration, self.taken_back, self.only_released, self.strays):
            problem = check()
            if problem and problem.steps:
                if check not in (self.unfinished, self.uncommitted) and self.edited():
                    first = "git commit -am '<what it does>'  # your own edits first, or the next steps stop at them"
                    problem = replace(problem, steps=[first, *problem.steps])
                warn(f"{problem}\nThen run '{RUN} status' again: it shows one repair at a time.")
                return
            if problem:
                warn(str(problem))

    def edited(self) -> list[str]:
        return self.git.paths("diff", "--name-only", "-z", "HEAD")

    @functools.cached_property
    def patches(self) -> dict[str, str]:
        with contextlib.suppress(WorkbenchError):  # A wrong order is an error of build, not of this.
            return {n: c for n, c in self.bench.patch_branches().items()
                    if self.git.run("merge-base", self.mirror or "", c, check=False).returncode == 0}
        return {}

    def fork_only(self, paths: Sequence[str]) -> set[str]:
        """Those of the paths that belong to the fork, so that a change of them is never a patch."""
        tree = (*self.config.protected, *SHIPPED, CONFIG_NAME)
        return {path for path in paths if any(path == t or path.startswith(t.rstrip("/") + "/") for t in tree)}

    def unfinished(self) -> Problem | None:
        """In the middle of a merge, every command of another repair stops."""
        folder = Path(self.git.out("rev-parse", "--absolute-git-dir"))
        merged, branch = self.git.commit("MERGE_HEAD"), self.git.out("branch", "--show-current")
        if (merged and self.upstream and merged != self.integration and branch in (self.b.develop, self.b.integration, self.b.release)
                and self.git.is_ancestor(merged, self.upstream)):
            return Problem(f"A 'git merge' with commits of upstream has stopped in this checkout, on {branch}. Do not finish it: "
                           "only 'sync' protects the files of the fork and runs the gates.", ["git merge --abort"])
        marks = {"merge": "MERGE_HEAD", "cherry-pick": "CHERRY_PICK_HEAD", "revert": "REVERT_HEAD", "rebase": "rebase-merge"}
        for command, mark in reversed(marks.items()):
            if (folder / mark).exists():
                return Problem(
                    f"A 'git {command}' has stopped in this checkout, and waits for you.",
                    ["in each file that 'git status' lists under 'Unmerged paths', keep what both sides want, then 'git add' it",
                     f"GIT_EDITOR=true git {command} --continue"],
                    f"To drop it instead: git {command} --abort",
                )
        return None

    def uncommitted(self) -> Problem | None:
        """Edits on a branch that is no place for them can still be moved as they are."""
        branch, paths = self.git.out("branch", "--show-current"), self.edited()
        if not paths or branch not in (self.b.develop, self.b.release, self.b.candidate, self.b.mirror):
            return None
        fork_only = len(self.fork_only(paths)) == len(paths)
        start = self.b.integration if fork_only else self.b.mirror
        text = f"{some(paths)} changed on {branch}, and not committed. That is no place to make changes."
        new = self.git.paths("ls-files", "--others", "--exclude-standard", "-z")
        edits = self.git.run("stash", "create", check=False).stdout.strip()
        if not edits or self.git.carry("HEAD", edits, start)[1]:
            if branch != self.b.develop:
                return Problem(f"{text} They do not fit on {start} as they are, so they have to be made there anew.")
            return Problem(f"{text} They do not fit on {start} as they are.", ["git commit -am '<what it does>'"])
        return Problem(
            text,
            [f"git stash && git switch -c {'fork' if fork_only else 'fix'}/<name> {start} && git stash pop",
             # Without this, the edits come back to develop with the next switch.
             f"git commit -am '<what it does>' && git switch {self.b.develop}  # when the change is finished"],
            f"For a released version, start from {self.b.release} instead, and for this fork alone from {self.b.integration}."
            + (f"\nGit does not know these new files yet, and 'git commit -am' leaves them out until you 'git add' them: {some(new)}" if new else ""),
        )

    def behind(self) -> Problem | None:
        """What others have published would look like stray work, as develop can have it before integration does."""
        for name in (self.b.mirror, self.b.integration, self.b.develop, self.b.release):
            here, copy = self.git.branch(name), f"{self.config.origin_remote}/{name}"
            there = self.git.commit(f"refs/remotes/{copy}")
            if name == self.b.mirror and there and self.upstream and not self.git.is_ancestor(there, self.upstream):
                continue  # origin has something on the mirror that is not of upstream, which 'on_mirror' has just taken away.
            # If both have commits of their own, a push says so.
            if here and there and here != there and self.git.is_ancestor(here, there):
                return Problem(f"{name} is behind {copy}: somebody has published newer work.",
                               [f"git switch {name} && git merge --ff-only {copy} && git switch {self.b.develop}"])
        return None

    def restore(self, merge: str, before: str, target: str) -> list[str]:
        """Give back the fork's own files that a merge by hand has changed."""
        paths = self.bench.changes_to_protected(before, merge)
        if not paths or self.git.carry(merge, before, target)[1]:
            return []
        files = quoted(paths)
        change = f"git diff --binary --no-renames {self.git.short(merge)} {self.git.short(before)} -- {files}"
        return [f"{change} | git apply --3way --index && git commit -m \"Restore the fork's files\" -- {files}"]

    def on_mirror(self) -> Problem | None:
        """Every comparison takes the mirror for upstream, so work that was committed there would never be seen."""
        git, mirror = self.git, self.mirror or ""
        if not self.upstream or git.is_ancestor(mirror, self.upstream):
            return None
        me = git.run("config", "user.email", check=False).stdout.strip()
        others = set(git.lines("log", "--format=%ce", mirror, "--not", self.upstream)) - {me}
        # If upstream was there once, it has rewritten its history. That is a question for 'sync'.
        if others or mirror in git.run("reflog", "show", "--format=%H", self.config.upstream_ref, "--", check=False).stdout.split():
            return None
        number = git.count(mirror, f"^{self.upstream}")
        base = git.short(git.out("merge-base", mirror, self.upstream))
        return Problem(
            f"{plural(number, 'commit')} on {self.b.mirror} {'is' if number == 1 else 'are'} not of upstream. Nothing is committed there.",
            [f"git switch -c fix/<name> {self.b.mirror} && git branch -f {self.b.mirror} {base} && git switch {self.b.develop}"],
        )

    def merged_by_hand(self) -> Problem | None:
        """Why develop must not be released as it is: upstream was merged into it without sync."""
        if self.develop is None or self.integration is None or not self.upstream:
            return None
        # What a sync made carries an LKG tag. After a rollback, only develop may still have it.
        # A patch that was rebased onto a newer upstream brings that along, and build has checked it.
        known = ("--not", self.integration, "--tags=LKG-*", *self.patches.values())
        newest = self.git.run("merge-base", self.develop, self.upstream, check=False).stdout.strip()
        if not newest or not self.git.lines("rev-list", "--max-count=1", newest, *known):
            return None
        where, restore = f"up to {self.git.short(newest)}", []
        for row in self.git.lines("rev-list", "--first-parent", "--merges", "--parents", self.develop, *known):
            merge, before, *sources = row.split()
            if any(self.git.is_ancestor(source, self.upstream) for source in sources):
                where = f"in the merge {self.git.short(merge)}"
                restore = [f"git switch {self.b.develop} && {step}" for step in self.restore(merge, before, self.develop)]
        return Problem(
            f"{self.b.develop} has taken commits of upstream without sync, {where}. "
            "No gate has checked them, and protected files may have changed.",
            [*restore, f"{RUN} sync"],
        )

    def waiting_revert(self) -> Problem | None:
        """Somebody merged develop or a patch into integration and reverted that merge. For Git, the content is unwanted now."""
        git, integration, develop = self.git, self.integration or "", self.develop or ""
        ours = set(git.lines("rev-list", "--first-parent", develop, "--not", self.mirror or ""))
        for commit in self.patches.values():
            ours.update(self.own_commits(commit)[0])
        for sha in git.lines("rev-list", "--first-parent", "--reverse", integration, f"^{develop}"):
            match = re.search(r"This reverts commit ([0-9a-f]{40,64})", git.out("log", "-1", "--format=%B", sha))
            if match is None or git.commit(match[1]) is None:
                continue
            merged = git.out("log", "-1", "--format=%P", match[1]).split()[1:]
            # The subject: integration can have been moved forward to develop, and got a merge that was made there.
            made_there = git.out("log", "-1", "--format=%s", match[1]).endswith(f" into {self.b.develop}")
            if not merged or (ours.isdisjoint(merged) and not made_there):
                continue
            return Problem(
                f"{self.b.integration} reverted a merge of {self.b.develop} or of a patch, in {git.short(sha)}. The next merge of "
                f"{self.b.integration} would take that work out of {self.b.develop} too.",
                # 'ours' keeps the content of develop, and tells Git that the revert is dealt with.
                [f"git switch {self.b.develop} && git merge --no-edit {git.short(git.out('rev-parse', f'{sha}^'))}",
                 f"git merge --no-edit -s ours {git.short(sha)}"],
                "If step 1 stops with CONFLICT, keep what both sides want, 'git add' the files, 'git commit --no-edit', and go on with step 2.",
            )
        return None

    def waiting_conflict(self) -> Problem | None:
        """Until this is settled, nobody can tell what in these files is work of its own."""
        conflicts = self.git.merge_tree(self.develop or "", self.integration or "")[1]
        if not conflicts:
            return None
        return Problem(
            f"{self.b.develop} and {self.b.integration} changed the same lines in {some(conflicts)}.",
            [f"git switch {self.b.develop} && git merge --no-edit {self.b.integration}  # stops with CONFLICT",
             "in each of these files, keep what both sides want, then 'git add' them and 'git commit --no-edit'"],
        )

    def twice(self) -> Problem | None:
        """Git merges a change a second time if upstream took it too, or if it was both picked and merged, and the code beside it has changed."""
        git, develop, integration = self.git, self.develop or "", self.integration or ""
        waiting = not git.is_ancestor(integration, develop)
        merged = git.merge_tree(develop, integration)[0]
        # Not 'versions': of a commit that was picked and merged, often only one of the two can be taken out.
        for sha in git.lines("rev-list", "--no-merges", develop, "--not", integration, self.mirror or "", self.upstream):
            without, conflicts = git.carry(sha, f"{sha}^", merged)
            if conflicts or without == merged or not git.holds(f"{sha}^", sha, without):
                continue
            merge = f"git merge --no-edit {self.b.integration}"
            where = f"{self.git.out('log', '-1', '--format=%h %s', sha)}, in {some(self.changes(sha))}"
            text = (f"{self.b.develop} {f'would get, with a plain merge of {self.b.integration},' if waiting else 'has'} the code of a commit twice: "
                    f"{where}. Git does this when a change comes in a second time, by a merge or another cherry-pick, "
                    "and the code beside it has changed.")
            left, unclear = git.carry(sha, f"{sha}^", develop)
            result, conflicts = git.merge_tree(git.commit_tree(left, develop), integration)
            if not unclear and not conflicts and result != merged and git.holds(f"{sha}^", sha, result):
                steps = [f"git switch {self.b.develop} && git revert --no-edit {git.short(sha)}"]
                return Problem(text, [*steps, merge] if waiting else steps)
            by_hand = "in the files named, delete one of the two copies, then git commit -am 'Remove the second copy'"
            return Problem(text, [f"git switch {self.b.develop}" + (f" && {merge}" if waiting else ""), by_hand])
        return None

    def unchecked(self) -> Problem | None:
        """Upstream merged into integration with Git alone: no gate ran, and no file was protected."""
        name, tags = self.b.integration, self.bench.known_good()
        if not tags or not self.upstream:
            return None
        rows = self.git.lines(
            "log", "--first-parent", "--merges", "--format=%h %P %s", self.integration or "", "--not", *(sha for _, sha in tags)
        )
        for row in rows:
            merge, before, source, subject = row.split(" ", 3)
            if not subject.startswith("Merge upstream ") and self.git.is_ancestor(source, self.upstream):
                restore = [f"git switch {name} && {step} && git switch {self.b.develop}"
                           for step in self.restore(merge, before, self.integration or "")]
                return Problem(
                    f"{name} has taken commits of upstream without sync, in the merge {merge}, so no gate has checked them.",
                    [*restore, f"{RUN} gates {name}", f"git tag LKG-checked-{merge} {name}"],
                )
        return None

    def again(self, old: str, sha: str) -> bool:
        """Whether a commit only repeats an older one that was still there. After a revert it does not, and of a binary file nobody can tell."""
        changes = [[(path, self.git.counted(f"{one}^", one, path)) for path in self.changes(one)] for one in (old, sha)]
        return changes[0] == changes[1] and all(rows for _, rows in changes[0]) and self.git.holds(f"{old}^", old, f"{sha}^")

    def versions(self, *revisions: str) -> dict[str, str]:
        """Commits by what a rebase, a cherry-pick and an amendment keep: author, date and subject. The newest one wins."""
        found: dict[str, str] = {}
        for row in self.git.lines("log", "--no-merges", "--reverse", "--format=%H %at %ae %s", *revisions, "--not", self.mirror or "", self.upstream):
            sha, _, key = row.partition(" ")
            # But the same change once more, on top of itself, only shows how it was doubled.
            if not ((old := found.get(key)) and self.again(old, sha)):
                found[key] = sha
        return found

    def changes(self, commit: str) -> list[str]:
        return self.git.paths("diff", "--no-renames", "--name-only", "-z", f"{commit}^", commit)

    @functools.cached_property
    def fork_work(self) -> dict[str, set[str]]:
        """The commits on integration that change files of the fork, with their lines. A copy is no part of a patch."""
        return {key: self.rows(sha) for key, sha in self.versions("--first-parent", self.integration or "").items()
                if self.fork_only(self.changes(sha))}

    def rows(self, commit: str) -> set[str]:
        """The lines that a commit adds and removes, with their sign."""
        rows = self.git.lines("diff", "--no-color", "--no-ext-diff", "--no-renames", "-U0", f"{commit}^", commit)
        return {row for row in rows if row[:1] in ("+", "-") and not row.startswith(("+++ ", "--- "))}

    @functools.cached_property
    def fork_line(self) -> set[str]:
        return {sha for branch in (self.integration, self.develop)
                for sha in self.git.lines("rev-list", "--first-parent", branch or "", "--not", self.mirror or "", self.upstream)}

    @functools.cache  # noqa: B019
    def own_commits(self, commit: str) -> tuple[list[str], bool]:
        """The commits made on a patch branch itself, newest first, and whether history of the fork is in it as well."""
        beyond, fork = ("--not", self.mirror or "", self.upstream), self.fork_line
        line = self.git.lines("rev-list", "--first-parent", commit, *beyond)
        own = list(itertools.takewhile(lambda sha: sha not in fork, line))
        merges = set(self.git.lines("rev-list", "--merges", commit, *beyond))
        copies = {sha for key, sha in self.versions(commit).items() if key in self.fork_work and self.fork_only(self.changes(sha)) and self.rows(sha) <= self.fork_work[key]}
        foreign = bool(copies) or not fork.isdisjoint(self.git.lines("rev-list", commit, *beyond))
        return [sha for sha in own if sha not in merges | copies], foreign

    def has(self, target: str, commit: str) -> bool:
        """Whether the target has the change of this one commit already."""
        return self.git.holds(f"{commit}^", commit, target)

    def moved(self) -> Problem | None:
        """Upstream cannot take a patch that brings commits of the fork along."""
        for name, commit in self.patches.items():
            own, foreign = self.own_commits(commit)
            if not foreign:
                continue
            text = (f"{name} contains commits of the fork, so upstream cannot take it. Somebody started it from {self.b.integration} "
                    f"or {self.b.develop}, or merged or rebased it.")
            chosen: list[str] = []
            note = ""
            state = self.mirror or ""  # As the picks build it up. A commit that takes something out again counts, though upstream never had it.
            for sha in reversed(own):
                if self.has(state, sha):
                    continue
                if old := next((old for old in chosen if self.again(old, sha)), None):  # Two equal checks can both be right, so a person decides.
                    note += (f"{self.git.short(sha)} makes the same change as {self.git.short(old)}. "
                             f"If the patch wants it only once, leave {self.git.short(sha)} out of the cherry-pick.\n")
                chosen.append(sha)
                state = self.git.commit_tree(self.git.carry(f"{sha}^", sha, state)[0], state)
            picks = " ".join(self.git.short(sha) for sha in chosen)
            more = []
            for merge in self.git.lines("rev-list", "--first-parent", "--merges", "--reverse", commit, "--not", self.mirror or "", self.upstream):
                parents = self.git.out("log", "-1", "--format=%P", merge).split()
                if merge in self.fork_line or len(parents) != 2:
                    continue
                tree, conflicts = self.git.merge_tree(*parents)
                if not conflicts and tree != self.git.out("rev-parse", f"{merge}^{{tree}}"):  # Something was put into the merge.
                    auto = self.git.commit_tree(tree)
                    more.append(f"git diff --binary --no-renames {self.git.short(auto)} {self.git.short(merge)} | git apply --3way --index "
                                "&& git commit -m '<what it does>'")
            if own and not picks and not more and self.git.commit(f"refs/remotes/{self.config.origin_remote}/{name}"):
                warn(f"{text} Upstream has all of its own changes, so it can go: rename it here, and delete it on {self.config.origin_remote}")
                continue
            if own and not picks and not more:
                return Problem(f"{text} Upstream has all of its own changes, so it can go.",
                               [f"git branch -m {shlex.quote(name)} dropped/{shlex.quote(name)}"])
            if not own:  # develop was fast-forwarded to it, so its commits look like those of develop.
                rows = self.git.lines("log", "--first-parent", "--no-merges", "--reverse", "--format=%h %s",
                                      commit, "--not", self.mirror or "", self.upstream)
                text += f" Which of these commits belong to it: {'; '.join(rows[-10:])}."
                picks = "<those that belong to it, in this order>"
            return Problem(
                text,
                [f"git switch --detach {self.b.mirror}" + (f" && git cherry-pick {picks}" if picks else ""),
                 *more,
                 f"git branch -f {shlex.quote(name)} HEAD && git switch {self.b.develop}"],
                note + "If step 1 stops with CONFLICT, edit the files, 'git add' them, run 'GIT_EDITOR=true git cherry-pick --continue', "
                "and go on with step 2.",
            )
        return None

    def outdated(self) -> Problem | None:
        """Together with the newer version of the other patch, Git would merge the code that both have twice."""
        for name, old in self.bench.outdated(self.patches).items():
            steps = [old.step, "in each of these files, keep what both sides want, then 'git add' them and 'GIT_EDITOR=true git rebase --continue'",
                     f"git switch {self.b.develop}"] if old.stops else [f"{old.step} && git switch {self.b.develop}"]
            text = f"{name} builds on an older version of {old.other}."
            if old.compare:
                text = f"{name} and {old.other} have different versions of the same commit, and the last command drops the one in {name}."
                steps = [f"{old.compare}  # '-' is only in {name}, '+' only in {old.other}",
                         f"if {old.other} needs something of what only {name} has, put it there and commit it", *steps]
            return Problem(
                f"{text} A build with both would merge code of that commit a second time, and leaves {name} out.",
                steps,
                f"If {name} is on GitHub too, it needs 'git push --force-with-lease' afterwards.",
            )
        return None

    def in_integration(self) -> Problem | None:
        """Whoever merges develop into integration takes every patch along, and gets no error from Git."""
        git, rest = self.git, self.integration or ""
        changed = set(git.paths("diff", "--no-renames", "--name-only", "-z", self.mirror or "", rest))
        names, reverts, stuck, renew = [], [], [], []

        for name, commit in self.patches.items():
            own = self.own_commits(commit)[0]
            before = len(reverts) + len(stuck)
            for sha in own:
                files = self.changes(sha)
                if not files or not changed.issuperset(files) or not self.has(rest, sha) or self.has(self.mirror or "", sha):
                    continue
                tree, conflicts = git.carry(sha, f"{sha}^", rest)
                if conflicts:
                    stuck.append(sha)
                else:
                    rest = git.commit_tree(tree)
                    reverts.append(sha)
            if len(reverts) + len(stuck) > before:
                names.append(name)
                if any(git.is_ancestor(sha, self.integration or "") for sha in own):
                    renew.append(self.bench.renewal(name))
        if not names:
            return None
        text = (f"{', '.join(names)} is in {self.b.integration} too, so no build can leave it out. Somebody merged {self.b.develop} or "
                "the patch there.")
        if stuck:
            return Problem(f"{text} Later changes build on it. See docs/fork/guide.md, 'Take a patch out of integration'")
        return Problem(text, [
            f"git switch {self.b.develop} && git merge --no-edit {self.b.integration}",
            f"git switch {self.b.integration} && git revert --no-edit {' '.join(git.short(sha) for sha in reverts)}",
            *([" && ".join(renew)] if renew else []),
            # 'ours' keeps the patches in develop, which the revert would otherwise take out there too.
            f"git switch {self.b.develop} && git merge --no-edit -s ours {self.b.integration}",
        ], self.REBASE if renew else "")

    def taken_back(self) -> Problem | None:
        names = [name for name, commit in self.patches.items() if self.bench.taken_back(self.integration or "", commit)]
        if not names:
            return None
        return Problem(
            f"{self.b.integration} merged {', '.join(names)} and took it out again. Git takes it for merged, so a build leaves it out.",
            [" && ".join([*(self.bench.renewal(name) for name in names), f"git switch {self.b.develop}"])],
            self.REBASE,
        )

    def only_released(self) -> Problem | None:
        """A hotfix is made on the release branch, and the bug comes back with the next rebuild if develop does not get it."""
        git, b, develop = self.git, self.b, self.develop or ""
        release = self.release
        if release is None:
            return None
        rows = [row.split("\0") for row in git.lines(
            "log", "--first-parent", "--reverse", "--format=%H%x00%P%x00%s", release, "--not", develop, self.integration or "")]
        first = next((n for n, (_, parents, subject) in enumerate(rows) if " " in parents and subject.startswith("Release ")), None)
        if first is None:  # Whatever is there is older than the workbench.
            return None
        known, missing = self.versions(develop), []
        for sha, parents, subject in rows[first:]:
            merge = " " in parents
            if (merge or subject.startswith("Release ")) and missing:
                break  # One fix at a time.
            if not (merge and subject.startswith("Release ")):
                missing += [commit for key, commit in self.versions(sha, f"^{sha}^").items() if key not in known and not self.has(develop, commit)]
                if merge and missing:
                    break
        if not missing:
            return None
        picks = " ".join(git.short(sha) for sha in missing)
        if all(self.fork_only(self.changes(sha)) for sha in missing):
            steps = [f"git switch {b.integration} && git cherry-pick {picks}", f"git switch {b.develop} && git merge --no-edit {b.integration}"]
        else:
            steps = [f"git switch -c fix/<name> {b.mirror} && git cherry-pick {picks}", f"git switch {b.develop} && git cherry-pick {picks}"]
        named = "; ".join(git.out("log", "-1", "--format=%h %s", sha) for sha in missing[:5])
        return Problem(
            f"{b.release} has work that {b.develop} does not have: {named}. After a hotfix, {b.develop} needs it too.", steps,
            "If a step stops with CONFLICT, edit the files, 'git add' them, run 'GIT_EDITOR=true git cherry-pick --continue', "
            "and go on with the next step.",
        )

    def second_copy(self, built: str, current: str, path: str, sha: str) -> bool:
        """Whether all that is astray in a file are whole blocks that this commit added: too much of a coincidence for other work."""
        def added(before: str, after: str) -> list[list[str] | None]:
            lines = self.git.out("show", f"{after}:{path}").split("\n")
            return [None if start < end else sorted(lines[first:last]) for start, end, first, last in self.git.hunks(before, after, path)]

        if self.git.run("cat-file", "-e", f"{current}:{path}", check=False).returncode or self.git.run("cat-file", "-e", f"{sha}:{path}", check=False).returncode:
            return False
        extra, whole = added(built, current), added(f"{sha}^", sha)
        return bool(extra) and self.git.mode(built, path) == self.git.mode(current, path) and all(
            block and sum(bool(line.strip()) for line in block) > 2
            and any(one and sorted(one * (len(block) // len(one))) == block for one in whole) for block in extra)

    def only_older(self, built: str, current: str, path: str, ahead: collections.Counter[str] | None) -> bool:
        """Whether a file only lacks what a patch has got since develop took it. That is no work of develop, and must not be taken out of the patch."""
        return (ahead is not None and bool(missing := self.git.counted(current, built, path)) and missing <= ahead
                and self.git.mode(current, path) == self.git.mode(built, path))

    def repeated(self) -> Problem | None:
        """The same commit came in more than once, and develop has its lines more often than all changes together add them.
        Then no command is safe to give."""
        git, seen = self.git, collections.defaultdict[str, list[str]](list)
        start = git.out("merge-base", self.develop or "", self.upstream)
        for row in git.lines("log", "--no-merges", "--format=%H %at %ae %s", self.develop or "", "--not", self.mirror or "", self.upstream):
            seen[row.partition(" ")[2]].append(row.partition(" ")[0])

        def lines(where: str, path: str) -> list[str]:
            return git.run("show", f"{where}:{path}", check=False).stdout.split("\n")

        def wanted(path: str) -> collections.Counter[str]:
            """How often each line may be there: as in upstream, and once more for each different change that adds it."""
            found = collections.Counter(lines(start, path))
            for commits in seen.values():
                most: collections.Counter[str] = collections.Counter()  # One version can have come in where the code was already.
                for sha in commits:
                    most |= self.git.counted(f"{sha}^", sha, path)
                found.update({row[1:]: many for row, many in most.items() if row[0] == "+"})
            return found

        for sha in (commits[-1] for commits in seen.values() if len(commits) > 1):
            for path in self.changes(sha):
                own, now, expected = lines(sha, path), lines(self.develop or "", path), None
                for _, _, first, last in git.hunks(f"{sha}^", sha, path):
                    unique = [line for line in own[first:last] if len(line.strip()) > 3 and own.count(line) == 1]
                    if sum(now.count(line) > 1 for line in unique) * 2 < max(1, len(unique)):
                        continue
                    expected = expected or wanted(path)  # Reads each commit, so only if there is a reason.
                    double = [line for line in unique if now.count(line) > max(1, expected[line])]
                    if len(double) * 2 < max(1, len(unique)):
                        continue
                    one, two = [number for number, line in enumerate(now, 1) if line == double[0]][:2]
                    return Problem(
                        f"{self.b.develop} has the code of a commit twice: {git.out('log', '-1', '--format=%h %s', sha)}, in {path}, lines {one} and {two}. "
                        "It came in more than once.",
                        [f"git switch {self.b.develop}", f"in {path}, compare the code around the two lines, and delete the copy that is not wanted",
                         f"git commit -am 'Remove the second copy of {git.short(sha)}'"],
                    )
        return None

    def strays(self) -> Problem | None:
        """Compare develop with integration plus the patches that it has taken, without a checkout."""
        git, integration, develop = self.git, self.integration or "", self.develop or ""
        # What integration has and develop does not is waiting, not astray.
        current, built = git.merge_tree(develop, integration)[0], integration
        newest = git.run("merge-base", develop, self.upstream, check=False).stdout.strip()
        if newest and not git.is_ancestor(newest, integration):  # It came with a patch that starts from a newer upstream.
            tree, conflicts = git.merge_tree(integration, newest)
            built = git.commit_tree(git.settle(tree, conflicts, current) if conflicts else tree)
        in_develop = self.versions(develop)

        def took(name: str, sha: str) -> str | None:
            """The commit as develop has it, if it does."""
            conflicts = git.carry(f"{sha}^", sha, current)[1]
            if self.has(current, sha):
                return sha
            # Where a file has the same content as another one, Git can see a rename and a conflict.
            if conflicts and not git.paths("diff", "--no-renames", "--name-only", "-z", sha, current, "--", *self.changes(sha)):
                return sha
            # The patch or develop has changed since then. Lines in common alone can also come from the same work done twice.
            version = in_develop.get(git.out("log", "-1", "--format=%at %ae %s", sha))
            if version and not self.rows(version).isdisjoint(self.rows(sha)) and (self.has_part_of(version) or self.has_part_of(sha)):
                return version
            # Taken according to the history, but it does not apply: the content was settled by hand.
            settled = conflicts and (git.is_ancestor(sha, develop) or f"- {sha}" in self.cherry(self.patches[name]))
            return sha if settled else None

        # A patch can have got more commits since develop took it.
        commits = [(name, sha) for name, commit in self.patches.items() for sha in reversed(self.own_commits(commit)[0])]
        with ThreadPoolExecutor(min(8, os.cpu_count() or 1)) as pool:  # Read-only, so safe side by side.
            has = list(pool.map(lambda pair: took(*pair), commits))
        taken: dict[str, str] = {}
        done: set[str] = set()  # Patches that build on one another share commits.
        ahead: dict[str, collections.Counter[str]] = {}  # By file, the lines that a patch has got since develop took it.
        for (name, mine), sha in zip(commits, has, strict=True):
            if sha is None:
                continue
            taken[name] = self.patches[name]
            if mine in done or self.has(built, sha):
                continue
            done.add(mine)
            tree, conflicts = git.carry(f"{sha}^", sha, built)
            if conflicts and sha != mine:  # The conflict in develop can have been with stray work, which built does not have.
                other, still = git.carry(f"{mine}^", mine, built)
                if not still:
                    tree, conflicts = other, still
                    for path in self.changes(mine):
                        more = self.git.counted(f"{mine}^", mine, path) - self.git.counted(f"{sha}^", sha, path)
                        ahead[path] = ahead.get(path, collections.Counter()) + more
            # Somebody has settled a conflict by hand in develop, so there any content can be right. 'build' says how to go on.
            built = git.commit_tree(git.settle(tree, conflicts, current) if conflicts else tree)
        # A build keeps the fork's own files as integration has them, also where a patch changes one.
        paths = git.paths("diff", "--no-renames", "--name-only", "-z", built, current)
        waiting = git.paths("diff", "--no-renames", "--name-only", "-z", integration, current)
        own = self.fork_only([*paths, *waiting])
        strays = sorted({path for path in paths if path not in own and not self.only_older(built, current, path, ahead.get(path))} | (own & set(waiting)))
        if not strays:
            return self.repeated()
        # Only of a patch: the commit that brought work of its own has added these lines too.
        for sha in dict.fromkeys(mine for (_, mine), sha in zip(commits, has, strict=True) if sha):
            if copies := [path for path in self.changes(sha) if path in strays and self.second_copy(built, current, path, sha)]:
                files, merge = quoted(copies), f"git merge --no-edit {self.b.integration}"
                waits = "" if git.is_ancestor(integration, develop) else f" && {merge}"
                step = (f"git switch {self.b.develop}{waits} && git restore --source={git.short(built)} --staged --worktree -- {files} "
                        f"&& git commit -m 'Remove the second copy of {git.short(sha)}' -- {files}")
                return Problem(
                    f"{self.b.develop} has the code of a commit twice: {git.out('log', '-1', '--format=%h %s', sha)}, in {some(copies)}. "
                    "Git does this when a change comes in a second time, by a merge or another cherry-pick, and the code beside it has changed.",
                    [step],
                )
        if problem := self.repeated():
            return problem
        steps, by_hand = self.steps_for_strays(built, current, strays, taken)
        return Problem(
            f"{self.b.develop} has changes that are in no patch branch and not on {self.b.integration}: {some(strays)}. "
            "The next rebuild would lose them.",
            steps,
            (f"By hand, as they build on other changes, or a patch has them already: {', '.join(by_hand)}. " if by_hand else "")
            + f"The two numbers after 'git diff' are {self.b.develop} without and with these changes. "
            "For a change that only this fork wants, see docs/fork/guide.md, 'Move work out of develop'.",
        )

    @functools.cache  # noqa: B019
    def cherry(self, commit: str) -> list[str]:
        return self.git.lines("cherry", self.develop or "", commit)

    def has_part_of(self, commit: str) -> bool:
        """Whether develop has lines of a commit that it cannot have from integration, so it took the commit and changed it."""
        for path in self.changes(commit):
            new, old, theirs, ours = (set(self.git.run("show", f"{side}:{path}", check=False).stdout.splitlines())
                                      for side in (commit, f"{commit}^", self.integration, self.develop))
            if any(line.strip() for line in (new - old - theirs) & ours):
                return True
        return False

    def holders(self, before: str, after: str, path: str) -> set[str]:
        """The patches that have every line which a change adds to a file. In the branch of another patch, the lines would come twice."""
        def added(old: str, new: str) -> set[str]:
            return {row for row in self.git.counted(old, new, path) if row[0] == "+" and len(row.strip()) > 4}

        lines = added(before, after)
        return {name for name, commit in self.patches.items()
                if lines and lines <= added(self.git.out("merge-base", self.mirror or "", commit), commit)}

    def steps_for_strays(
        self, built: str, current: str, strays: Sequence[str], taken: dict[str, str]
    ) -> tuple[list[str], list[str]]:
        """Commands that take each change out of develop to where it applies: integration, a new patch, or an old one."""
        b = self.b
        start = self.git.commit_tree(f"{built}^{{tree}}")
        change = self.git.commit_tree(current, start)

        def misfits(target: str) -> set[str]:
            """The paths where the change has a conflict with the target, or nothing to change there."""
            tree, conflicts = self.git.merge_tree(self.git.commit_tree(f"{target}^{{tree}}", start), change)
            return {*conflicts, *strays}.difference(set(self.git.paths("diff", "--no-renames", "--name-only", "-z", target, tree)) - set(conflicts))

        own = self.fork_only(strays)
        fork_only = [path for path in strays if path in own]
        rest = [path for path in strays if path not in own]
        steps: list[str] = []

        def step(switch: str, paths: Sequence[str], then: str, start: str = start) -> None:
            files = quoted(paths)
            # Not the two branches: integration can be ahead of develop, and a patch can touch the same file.
            # The paths at the end keep other staged work out of the commit.
            steps.append(f"git switch {switch} && git diff --binary --no-renames {self.git.short(start)} {self.git.short(change)} -- {files} "
                         f"| git apply --3way --index && git commit -m '<what it does>' -- {files} && git switch {b.develop}{then}")

        if fork_only:
            step(b.integration, fork_only, f" && git merge --no-edit {b.integration}", self.integration or "")
        held = misfits(b.mirror) if rest else set()
        fresh = [path for path in rest if path not in held]
        if fresh:
            step(f"-c fix/<name> {b.mirror}", fresh, "  # one such branch for each change; do not cherry-pick it, develop has it")
        rest = [path for path in rest if path in held]
        holders = {path: self.holders(start, change, path) for path in rest}
        for name, commit in taken.items():  # A change of lines that a patch brought belongs to that patch.
            touched = set(self.git.paths("diff", "--no-renames", "--name-only", "-z", f"{b.mirror}...{commit}")) & set(rest)
            fitting = [path for path in rest if path in touched - misfits(commit) and name in (holders[path] or {name})] if touched else []
            if fitting:
                step(shlex.quote(name), fitting, "")
                rest = [path for path in rest if path not in fitting]
        fitting = [path for path in rest if not holders[path] and path not in misfits(b.integration)] if rest else []
        if fitting:  # It builds on lines that only the fork has.
            step(b.integration, fitting, f" && git merge --no-edit {b.integration}")
        return steps, [path for path in rest if path not in fitting]


class Staged:
    """A merge prepared on its own branch and worktree, promoted only when it passes.

    A merge that conflicts or fails a gate stays in place, so that it can be repaired
    there and continued. The branch is the marker that one is in progress."""

    def __init__(self, bench: Workbench, operation: str, target: str) -> None:
        self.bench = bench
        self.git = bench.git
        self.operation = operation
        self.target = target
        self.branch = f"workbench/{operation}"
        self.path = bench.cache / operation
        # It is elsewhere if the repository or the cache directory has moved since.
        holder = bench.checkout_of(self.branch)
        if holder and holder.root.match(f"fork-workbench/*/{operation}"):
            self.path = holder.root
        self.tree = Git(self.path)

    def exists(self) -> bool:
        return self.git.branch(self.branch) is not None

    def require_unused(self) -> None:
        if self.exists():
            raise WorkbenchError(
                f"a {self.operation} is already waiting in {self.path}. "
                f"Finish it with '{RUN} {self.operation} --continue' or drop it with '{RUN} {self.operation} --abort'."
            )

    def remove(self) -> None:
        self.bench.drop_worktree(self.path)
        if self.exists():
            self.git.run("branch", "--quiet", "-D", self.branch)

    def abort(self) -> int:
        if not self.exists():
            say(f"No {self.operation} is in progress.")
            return 0
        last = self.git.short(self.branch)
        head = self.tree.commit("HEAD") if self.path.is_dir() else None
        if head and self.git.commit(head) and not self.git.is_ancestor(head, self.branch):
            last += f", and {self.git.short(head)}, which was on no branch"
        self.remove()
        say(f"Dropped the waiting {self.operation}, last commit {last}. {self.target} was not touched.")
        return 0

    def start(self, base: str) -> None:
        self.bench.cache.mkdir(parents=True, exist_ok=True)
        if self.path.is_dir() and self.tree.run("status", "--porcelain", check=False).stdout:
            raise WorkbenchError(f"{self.path} has uncommitted work, but not on {self.branch}. Save it, then delete that folder.")
        self.bench.drop_worktree(self.path)
        try:
            self.git.run("worktree", "add", "--quiet", "-b", self.branch, str(self.path), base, quiet_hooks=True)
        except BaseException:
            self.remove()
            raise

    def merge(self, base: str, source: str, message: str, protected: Sequence[str]) -> list[str]:
        """Merge source into base. Returns the conflicting paths, or commits and returns none."""
        self.start(base)
        try:
            conflicts = merge_commit(self.tree, base, source, message, protected)
        except BaseException:
            self.remove()
            raise
        return conflicts

    def resume(self, base: str) -> str:
        """Check that the waiting merge is complete, and return the commit it merged."""
        if not self.exists():
            raise WorkbenchError(f"no {self.operation} is in progress")
        if not self.path.is_dir():
            self.bench.drop_worktree(self.path)
            self.git.run("worktree", "add", "--quiet", str(self.path), self.branch, quiet_hooks=True)
        merging = self.tree.run("rev-parse", "--verify", "--quiet", "MERGE_HEAD", check=False).returncode == 0
        work = self.tree.uncommitted()
        if merging or work:
            named = "" if merging else ": " + ", ".join(line[3:] for line in work[:5])
            raise WorkbenchError(
                f"{self.path} has uncommitted work{named}. "
                f"Resolve it, 'git add' it and 'git commit' it there. Delete files that do not belong to it."
            )
        head = self.require_head()
        if not self.git.is_ancestor(base, head):
            raise WorkbenchError(f"{self.target} has moved since; run '{RUN} {self.operation} --abort' and start again")
        first = self.git.lines("rev-list", "--first-parent", "--reverse", f"{base}..{head}")[:1]
        source = self.git.commit(f"{first[0]}^2") if first else None
        if source is None:
            raise WorkbenchError(f"{self.path} does not hold a merge; run '{RUN} {self.operation} --abort' and start again")
        return source

    def require_head(self) -> str:
        """The staged commit. The worktree must still be on the staging branch, or the
        gates would test one commit while another is promoted."""
        head = self.tree.out("rev-parse", "HEAD")
        if head != self.git.branch(self.branch):
            raise WorkbenchError(f"{self.path} is no longer on {self.branch}; check that branch out there")
        return head

    def promote(self, head: str, base: str, tag: str | None, message: str) -> None:
        """Tag the checked commit and move the target to it: both, or neither."""
        if self.require_head() != head:
            raise WorkbenchError(f"{self.path} got another commit while the gates ran; run '{RUN} {self.operation} --continue'")
        if tag:
            self.git.run("tag", "-a", tag, head, "-m", message)
        try:
            self.bench.move_branch(self.target, head, base)
        except BaseException:
            if tag:
                self.git.run("tag", "-d", tag)
            raise
        self.remove()

    def conflict_help(self, conflicts: list[str]) -> str:
        # Only a help for the reader, so the message goes out without it if Git cannot say.
        causes = self.tree.run("log", "--merge", "--right-only", "--format=  %h %s", check=False).stdout.splitlines()
        return (
            f"{plural(len(conflicts), 'file')} in conflict:\n"
            + "".join(f"  {path}\n" for path in conflicts)
            + ("Changed there by these commits, newest first. 'git show <commit>' has the reason:\n" if causes else "")
            + "".join(f"{line}\n" for line in causes[:10]) + (f"  and {len(causes) - 10} more\n" if len(causes) > 10 else "")
            + f"{self.target} was not touched. The merge waits in a folder of its own. To finish it:\n"
            + ("Above ======= is the text of the fork, below it that of upstream. Keep what the fork changed on purpose, "
               "such as its name, and take in what is new upstream.\n"
               f"NEVER put the code of a patch in here, even if it is to be kept: it is in {self.bench.config.branches.develop}, "
               "and meets this update there.\n" if self.operation == "sync" else "")
            + "Edit only the lines between the markers. NEVER write the whole file anew.\n"
            + self.steps("resolve the conflict in each file named above", "git commit --all --no-edit")
        )

    def failure_help(self, gate: str) -> str:
        return (
            f"gate {gate} failed. {self.target} was not touched. The merge waits in a folder of its own. To repair it:\n"
            + self.steps("repair the cause", "git add --all && git commit -m 'Repair the merge'")
        )

    def steps(self, work: str, commit: str) -> str:
        return (
            f"  1. cd {shlex.quote(str(self.path))}\n"
            f"  2. {commit}  # after you {work}\n"
            f"  3. cd {shlex.quote(str(self.git.root))} && {RUN} {self.operation} --continue\n"
            f"To drop it instead: {RUN} {self.operation} --abort"
        )


def merge_commit(tree: Git, base: str, source: str, message: str, protected: Sequence[str] = ()) -> list[str]:
    """Merge source into the checked-out commit, keeping protected paths as they are in base.

    Protected paths are put back before conflicts are counted: the fork's version wins
    there in any case, so a conflict in one of them is not a question for the user."""
    # Resolutions are looked up below, once protected paths are settled. Recorded here, the choice of the
    # fork's version would silently win in every later merge of the clone, develop with integration included.
    result = tree.run(
        "-c", "rerere.enabled=false", *FOLLOW_RENAMES,
        "merge", "--no-ff", "--no-commit", "-m", message, source, check=False, quiet_hooks=True,
    )
    for line in (result.stdout + result.stderr).splitlines():
        if line.startswith("Path updated:"):
            say(line)
    if tree.run("rev-parse", "--verify", "--quiet", "MERGE_HEAD", check=False).returncode != 0:
        raise WorkbenchError(f"git merge {source} failed:\n{(result.stderr or result.stdout).strip()}")
    if protected:
        # Before the restore: a case variant of a protected name that is still in the index
        # makes removing the protected name fail on a file system that ignores case.
        drop_case_variants(tree, base, protected)
    for path in protected:
        # 'git rm' would also walk the worktree, where a name that differs only in case
        # from this one is the same file on a case-insensitive file system, and it refuses.
        for entry in tree.paths("ls-files", "-z", "--", path):
            tree.run("update-index", "--force-remove", "--", entry)
        if tree.paths("ls-tree", "-r", "--name-only", "-z", base, "--", path):
            tree.run("checkout", "--quiet", base, "--", path, quiet_hooks=True)
            tree.run("clean", "-fdq", "--", path, quiet_hooks=True)
        else:
            tree.run("clean", "-fdqx", "--", path, quiet_hooks=True)
    drop_moved_aside(tree, base, source, protected)
    if tree.unmerged():
        reused = tree.run("-c", "rerere.enabled=true", "-c", "rerere.autoupdate=true", "rerere", check=False, quiet_hooks=True)
        for line in (reused.stdout + reused.stderr).splitlines():
            if "previous resolution" in line:
                say(f"{line} Check that it still fits.")
    conflicts = tree.unmerged()
    if not conflicts:
        tree.run("commit", "--quiet", "--allow-empty", "-m", message, quiet_hooks=True)
    return conflicts


def drop_case_variants(tree: Git, base: str, protected: Sequence[str]) -> None:
    """Where the file system ignores case, as on macOS, Tooling/Workbench.py from upstream is the
    same file as the protected tooling/workbench.py, and a checkout may leave either one there."""
    names = [str(PurePosixPath(path)).casefold() for path in protected]
    ours = set(tree.paths("ls-tree", "-r", "--name-only", "-z", base))
    for path in sorted(set(tree.paths("ls-files", "-z")) - ours):
        folded = path.casefold()
        if any(folded == name or folded.startswith(f"{name}/") for name in names):
            say(f"Left out, because it differs from a protected path only in case: {path}")
            # 'git rm' would also unlink the worktree path, which on a file system that ignores
            # case is the protected file itself. Only the index is changed here; the restore of
            # protected paths that follows replaces the file.
            tree.run("update-index", "--force-remove", "--", path)


def drop_moved_aside(tree: Git, base: str, source: str, protected: Sequence[str]) -> None:
    """Where a protected path is a file on one side and a folder on the other, git moves the file
    aside, to README.md~HEAD or fork~<commit>, and reports a conflict there. The protected path is
    back in its place, so that copy goes. A name that either side has is a real file, not a copy."""
    prefixes = tuple(f"{PurePosixPath(path)}~" for path in protected)
    moved = [path for path in tree.unmerged() if path.startswith(prefixes)]
    if not moved:
        return
    real = {path for side in (base, source) for path in tree.paths("ls-tree", "-r", "--name-only", "-z", side)}
    for path in moved:
        if path not in real:
            tree.run("rm", "--quiet", "--force", "--", path, quiet_hooks=True)


# ── Setup ───────────────────────────────────────────────────────────────────

SETUP_BRANCH = "fork/workbench"  # Where init puts its files in a fork that has the branches already.
SHIPPED = ("tooling/workbench.py", ".github/workflows/sync-upstream.yml", "docs/fork")

CONFIG_TEXT = """\
# Settings of tooling/workbench.py. Every setting is described in docs/fork/guide.md.

upstream_remote = {remote}
upstream_branch = {branch}

# Files and directories that belong to the fork. A sync keeps the fork's version of
# them whatever upstream does, and "check" reports a patch that touches one.
protected = [
    "workbench.toml",
    "tooling/workbench.py",
    ".github/workflows/sync-upstream.yml",
    "docs/fork/",
]

[patches]
# Text that must not appear in a patch or its commit message, as regular expressions.
forbidden = ["/home/[A-Za-z0-9._-]+/", "/Users/[A-Za-z0-9._-]+/"]

# Gates run in this order, each in a shell at the top of a clean checkout.
# Set blocking = false for a check that upstream itself does not pass.
{gates}"""


def detect_gates(root: Path) -> list[tuple[str, str]]:
    """Suggest gates from the files of a project. The user reviews them."""

    def has(*names: str) -> bool:
        return any((root / name).exists() for name in names)

    def read(name: str) -> str:
        path = root / name
        return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""

    gates: list[tuple[str, str]] = []
    installers = [
        ("pnpm-lock.yaml", "pnpm", "pnpm install --frozen-lockfile"),
        ("bun.lock", "bun", "bun install --frozen-lockfile"),
        ("yarn.lock", "yarn", "yarn install " + ("--immutable" if has(".yarnrc.yml") else "--frozen-lockfile")),
        ("package-lock.json", "npm", "npm ci"),
    ]
    node = next((row for row in installers if has(row[0])), None)
    if node:
        gates.append(("node-install", node[2]))
        try:
            package = json.loads(read("package.json") or "{}")
        except ValueError:
            package = {}
        scripts = package.get("scripts") if isinstance(package, dict) else None
        for name in ("build", "typecheck", "lint", "test"):
            script = scripts.get(name) if isinstance(scripts, dict) else None
            if script and "no test specified" not in str(script):
                gates.append((f"node-{name}", f"{node[1]} run {name}"))
    project = read("pyproject.toml")
    if project or has("setup.py", "requirements.txt"):
        # -P keeps Python from importing a file of upstream's from the directory it runs in.
        runner = "uv run " if has("uv.lock") else "python3 -P -m "
        if has("uv.lock"):
            gates.append(("python-lock", "uv lock --check"))
        if has("ruff.toml", ".ruff.toml") or "[tool.ruff" in project:
            gates.append(("python-lint", runner + "ruff check ."))
        if has("tests", "test", "pytest.ini") or "[tool.pytest" in project:
            gates.append(("python-test", runner + "pytest -q"))
    if has("Cargo.toml"):
        locked = " --locked" if has("Cargo.lock") else ""
        gates += [("rust-build", f"cargo check --all-targets{locked}"), ("rust-test", f"cargo test{locked}")]
    if has("go.mod"):
        gates += [("go-build", "go build ./..."), ("go-vet", "go vet ./..."), ("go-test", "go test ./...")]
    if gates:
        return gates  # A Makefile beside these mostly calls the same commands.
    if has("meson.build"):
        return [("build", "meson setup _build && meson compile -C _build"), ("test", "meson test -C _build")]
    if has("CMakeLists.txt"):
        gates.append(("build", "cmake -S . -B _build && cmake --build _build"))
        if re.search(r"enable_testing|include\s*\(\s*CTest", read("CMakeLists.txt"), re.IGNORECASE):
            gates.append(("test", "ctest --test-dir _build --output-on-failure"))
    elif has("autogen.sh", "configure.ac", "configure"):
        prepare = "NOCONFIGURE=1 ./autogen.sh && " if has("autogen.sh") else "" if has("configure") else "autoreconf -fi && "
        gates.append(("build", prepare + "./configure && make"))
    elif has("Makefile", "GNUmakefile"):
        gates.append(("build", "make"))
        target = re.search(r"^(check|test)\s*:(?!=)", read("Makefile") or read("GNUmakefile"), re.MULTILINE)
        if target:
            gates.append(("test", f"make {target[1]}"))
    return gates


def gate_text(gates: Sequence[tuple[str, str]]) -> str:
    if not gates:
        return '# [[gate]]\n# name = "test"\n# run = "make test"\n'
    # A JSON string is also a valid TOML string.
    return "\n".join(f"[[gate]]\nname = {json.dumps(name)}\nrun = {json.dumps(run)}\n" for name, run in gates)


def refuse_shallow(git: Git) -> None:
    if git.out("rev-parse", "--is-shallow-repository") == "true":
        raise WorkbenchError("this clone is shallow, so its history cannot be compared: git fetch --unshallow")


def refuse_links(root: Path, path: Path) -> None:
    """A link in upstream's tree would send what init writes to any place of upstream's choice."""
    for part in (path, *path.parents):
        if part == root:
            return
        if part.is_symlink():
            raise WorkbenchError(f"upstream has a symbolic link at {part.relative_to(root)}, where init puts files")


def init(args: argparse.Namespace) -> int:
    template = Path(__file__).resolve().parents[1]
    found = Git(Path.cwd()).run("rev-parse", "--show-toplevel", check=False)
    if found.returncode != 0:
        raise WorkbenchError("run this inside a clone of your fork")
    git = Git(Path(found.stdout.rstrip("\n")))
    if git.root.resolve() == template:
        raise WorkbenchError("this is Fork Workbench itself; run the command inside a clone of your fork")
    absent = [name for name in SHIPPED if not (template / name).exists()]
    if absent:
        raise WorkbenchError(f"{template} is not a complete copy of Fork Workbench: no {', '.join(absent)}")
    refuse_shallow(git)
    names = Branches()
    config = Config(upstream_remote=args.remote)
    # Look on origin too: a fresh clone has no local copies of these branches.
    integration, mirror = (Workbench(git, config).find(name) for name in (names.integration, names.mirror))
    if bool(integration) != bool(mirror):
        raise WorkbenchError(f"only one of {names.mirror} and {names.integration} exists; create or rename the other first")
    if integration and git.lines("ls-tree", "--name-only", integration, "--", CONFIG_NAME):
        raise WorkbenchError(f"already set up: {names.integration} has a {CONFIG_NAME}")
    if integration and git.branch(SETUP_BRANCH):
        raise WorkbenchError(f"branch {SETUP_BRANCH} exists already; merge or delete it first")
    for name in () if integration else (names.mirror, names.integration, names.develop):
        # Git cannot have both. It would refuse halfway, with some of the branches made.
        blocking = git.lines("for-each-ref", "--format=%(refname:lstrip=2)", f"refs/heads/{name}/")
        if blocking:
            raise WorkbenchError(
                f"git cannot create the branch {name} beside {', '.join(blocking[:5])}. Rename each one first, "
                f"for example: git branch -m {shlex.quote(blocking[0])} {shlex.quote('topic/' + blocking[0].removeprefix(name + '/'))}"
            )

    if args.remote in git.lines("remote"):
        if args.upstream and args.upstream != git.out("remote", "get-url", args.remote):
            raise WorkbenchError(f"remote {args.remote!r} already points to {git.out('remote', 'get-url', args.remote)}")
    elif args.upstream:
        git.run("ls-remote", "--quiet", args.upstream, "HEAD")  # A wrong URL fails here, before anything changes.
        git.run("remote", "add", args.remote, args.upstream)
    else:
        raise WorkbenchError(f"there is no remote {args.remote!r}; name the project you forked with --upstream URL")
    branch = args.branch
    if branch is None:
        head = git.out("ls-remote", "--symref", args.remote, "HEAD").split()
        if len(head) < 2 or not head[1].startswith("refs/heads/"):
            raise WorkbenchError("cannot tell upstream's default branch; name it with --branch")
        branch = head[1].removeprefix("refs/heads/")
    bench = Workbench(git, replace(config, upstream_branch=branch))
    upstream = bench.fetch_upstream()

    with bench.temporary_checkout(integration or upstream) as tree:
        for name in (*SHIPPED, CONFIG_NAME):
            refuse_links(tree.root, tree.root / name)
        clash = [name for name in (*SHIPPED, CONFIG_NAME) if (tree.root / name).exists()]
        if clash and not integration:
            raise WorkbenchError(f"upstream already has {', '.join(clash)}, which this would overwrite")
        develop = bench.find(names.develop)
        if integration and develop and git.lines("ls-tree", "--name-only", develop, "--", "docs/fork"):
            # Older layouts kept the notes and drafts on develop only. They belong on integration,
            # and placeholders beside them would conflict when integration is merged into develop.
            tree.run("checkout", "--quiet", develop, "--", "docs/fork")
        gates = detect_gates(tree.root)
        for name in SHIPPED:
            source = template / name
            for file in [source] if source.is_file() else [f for f in source.rglob("*") if f.is_file()]:
                target = tree.root / file.relative_to(template)
                refuse_links(tree.root, target)
                if target.exists() and source.is_dir():
                    continue  # The fork's own notes and drafts.
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(file, target)
        text = CONFIG_TEXT.format(remote=json.dumps(args.remote), branch=json.dumps(branch), gates=gate_text(gates))
        parse_config(text)
        (tree.root / CONFIG_NAME).write_text(text, encoding="utf-8")
        tree.run("add", "--force", "--", *SHIPPED, CONFIG_NAME)
        tree.run("commit", "--quiet", "-m", f"Add the fork workbench {VERSION}", quiet_hooks=True)
        commit = tree.out("rev-parse", "HEAD")
    if integration:
        git.run("branch", "--no-track", SETUP_BRANCH, commit)
        say(f"This fork has the branches already. Created {SETUP_BRANCH} on top of {names.integration}; nothing else changed.")
        say(f"Next: git switch {SETUP_BRANCH}, review {CONFIG_NAME} and 'git diff {names.integration}', "
            f"then merge it into {names.integration}")
        return 0
    git.run("branch", "--no-track", names.mirror, upstream)
    git.run("branch", "--no-track", names.integration, commit)
    say(f"Created {names.mirror} at {git.short(upstream)} ({args.remote}/{branch}) and {names.integration} on top of it.")
    if bench.find(names.develop):
        say(f"{names.develop} already exists: merge {names.integration} into it yourself.")
    else:
        git.run("branch", "--no-track", names.develop, commit)
        say(f"Created {names.develop}.")
    say("Gates: " + (", ".join(name for name, _ in gates) if gates else "none recognized; a sync refuses to run without one"))
    say(f"Next: git switch {names.integration}, review {CONFIG_NAME}, then python3 tooling/workbench.py gates")
    say("Every step after that: step 3 onward in docs/fork/walkthrough.md")
    return 0


def run_command(gate: Gate, cwd: Path, root: Path) -> str | None:
    """Run a gate with its output shown as it comes. Returns the problem, or None."""
    process = subprocess.Popen(
        gate.run, shell=True, cwd=cwd, stdin=subprocess.DEVNULL, start_new_session=True,
        env={"CI": "true", **os.environ, "WORKBENCH_ROOT": str(root)},
    )
    try:
        code = process.wait(timeout=gate.timeout)
    except subprocess.TimeoutExpired:
        stop_group(process)
        return f"no result within {gate.timeout:g}s"
    except BaseException:
        stop_group(process)
        raise
    return None if code == 0 else f"exit status {code}"


def stop_group(process: subprocess.Popen[bytes]) -> None:
    """Stop the shell and everything it started, not the shell alone."""
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


# ── Command line ────────────────────────────────────────────────────────────


def add_staged_options(parser: argparse.ArgumentParser) -> None:
    """The options shared by the commands that prepare a merge and then promote it."""
    state = parser.add_mutually_exclusive_group()
    state.add_argument("--continue", dest="resume", action="store_true", help="check and promote a repaired merge")
    state.add_argument("--abort", action="store_true", help="drop a waiting merge")
    parser.add_argument("--push", action="store_true", help="push the result to the origin remote")


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Maintain a fork whose changes are meant to go upstream.")
    parser.add_argument("--version", action="version", version=f"workbench {VERSION}")
    commands = parser.add_subparsers(dest="command", required=True)

    setup = commands.add_parser("init", help="set up the branches, settings and files in a fork")
    setup.add_argument("--upstream", metavar="URL", help="the project that was forked, if it is not a remote yet")
    setup.add_argument("--remote", default="upstream", help="name of the remote for it (default: %(default)s)")
    setup.add_argument("--branch", help="upstream branch to follow (default: upstream's default branch)")

    commands.add_parser("status", help="show how far each branch is behind the one before it")

    gates = commands.add_parser("gates", help="run the gates on a clean checkout of a commit")
    gates.add_argument("revision", nargs="?", default="HEAD")
    gates.add_argument("--skip", action="append", default=[], metavar="GATE", help="leave out a gate (repeatable)")

    sync = commands.add_parser("sync", help="merge new upstream commits into integration, if the gates pass")
    add_staged_options(sync)
    sync.add_argument(
        "--checked", metavar="TREE", help="with --to: do not run the gates, but require that the merge gives this tree"
    )
    sync.add_argument("--skip", action="append", default=[], metavar="GATE", help="leave out a gate (repeatable)")
    sync.add_argument("--to", metavar="REF", help="stop at this upstream tag, branch or commit")
    sync.add_argument("--allow-deletions", action="store_true", help="accept a merge that deletes many files")
    sync.add_argument("--allow-rewrite", action="store_true", help="accept rewritten upstream history")
    sync.add_argument("--no-compare", action="store_true", help="do not rerun a failing gate on plain upstream")

    check = commands.add_parser("check", help="test every patch branch against the newest upstream")
    check.add_argument("branch", nargs="*", help="only these branches")
    mode = check.add_mutually_exclusive_group()
    mode.add_argument("--ready", action="store_true", help="also require complete drafts and passing gates")
    mode.add_argument("--json", action="store_true", help="print the result as JSON")
    check.add_argument("--write", action="store_true", help="update the generated table in pr-status.md")

    build = commands.add_parser("build", help="rebuild a candidate branch from integration plus the patch branches")
    choice = build.add_mutually_exclusive_group()
    choice.add_argument("--resolve", action="store_true", help="stop at the first conflict so that it can be resolved")
    choice.add_argument("--abort", action="store_true", help="drop a build that stopped at a conflict")
    build.add_argument("--skip", action="append", default=[], metavar="GATE", help="leave out a gate (repeatable)")
    build.add_argument("--no-compare", action="store_true", help="do not search for the patch that breaks a gate")

    release = commands.add_parser("release", help="merge develop into the release branch, if the gates pass, and tag it")
    add_staged_options(release)
    release.add_argument("--tag", help="name of the release tag (default: vYYYY.MM.DD)")

    rollback = commands.add_parser("rollback", help="return integration to an earlier LKG tag")
    rollback.add_argument("--tag", help="the tag to return to (default: the newest one before the current commit)")
    rollback.add_argument("--list", action="store_true", help="list the LKG tags")
    rollback.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    return parser


def dispatch(args: argparse.Namespace) -> int:
    if args.command == "init":
        return init(args)
    bench = Workbench.open(Path.cwd(), args.command)
    code = run_operation(bench, args)
    if args.command in ("status", "sync", "build", "release") and not getattr(args, "abort", False):
        Repairs(bench).show()
    return code


def run_operation(bench: Workbench, args: argparse.Namespace) -> int:
    match args.command:
        case "status":
            return bench.status()
        case "gates":
            return bench.gates(args.revision, args.skip)
        case "sync":
            with bench.only_one("sync"):
                return bench.sync(args)
        case "check":
            return bench.check(args)
        case "build":
            with bench.only_one("build"):
                return bench.build(args)
        case "release":
            with bench.only_one("release"):
                return bench.release(args)
        case "rollback":
            return bench.rollback(args)
    raise AssertionError(args.command)


def main(argv: Sequence[str] | None = None) -> int:
    for name in REPOSITORY_VARIABLES:
        os.environ.pop(name, None)
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="backslashreplace")  # A file name need not be valid text.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # Run the cleanup, and stop a running gate.
    args = make_parser().parse_args(argv)
    # The job that ran upstream's code chose both. An empty tree would run the gates here, beside the
    # token, and a refspec in --to would replace the ref that the commit is compared with.
    hashes = (getattr(args, "checked", None), getattr(args, "to", None))
    if hashes[0] is not None and not all(re.fullmatch(r"[0-9a-f]{40}([0-9a-f]{24})?", v or "") for v in hashes):
        make_parser().error("--checked needs the full hash of a tree, and --to with the full hash of a commit")
    try:
        return dispatch(args)
    except WorkbenchError as error:
        say(f"error: {error}", sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr, flush=True)
        return 130


if __name__ == "__main__":
    sys.exit(main())
