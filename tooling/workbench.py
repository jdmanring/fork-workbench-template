#!/usr/bin/env python3
"""Maintain a fork whose changes are meant to go upstream.

Commands:
    status      how far each branch is behind the one before it
    gates       run the configured gates on a clean checkout of a commit
    sync        merge new upstream commits into integration, if the gates pass
    rollback    return integration to an earlier last-known-good (LKG) tag

Settings come from workbench.toml at the top of the repository. Merges and gates
run in a separate worktree under the user cache directory, so the checkout you
are working in is never switched, and a gate sees committed files only.

Needs Python 3.11 and Git 2.38, and nothing else.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, fields, replace
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

CONFIG_NAME = "workbench.toml"

# Git exports these inside hooks. Any of them would point the commands below at
# another repository or index than the one named by their working directory.
REPOSITORY_VARIABLES = (
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_PREFIX",
    "GIT_NAMESPACE", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
)


class WorkbenchError(Exception):
    """A condition the user has to act on. The message is printed as it is."""


def say(message: str = "") -> None:
    print(message, flush=True)


def warn(message: str) -> None:
    print(f"warning: {message}", file=sys.stderr, flush=True)


def plural(count: int, noun: str) -> str:
    return f"{count} {noun}" + ("" if count == 1 else "s")


# ── Settings ────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Gate:
    name: str
    run: str
    blocking: bool = True
    timeout: float = 3600


@dataclass(frozen=True)
class Branches:
    mirror: str = "upstream-mirror"
    integration: str = "integration"
    develop: str = "develop"
    release: str = "main"


@dataclass(frozen=True)
class Config:
    upstream_remote: str = "upstream"
    upstream_branch: str = "main"
    origin_remote: str = "origin"
    protected: tuple[str, ...] = ()
    max_deleted_files: int = 100
    max_deleted_percent: float = 50
    branches: Branches = field(default_factory=Branches)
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
        kind = str(known[key].type)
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
    data["branches"] = build_section(Branches, data.get("branches", {}), "[branches]")
    config = replace(build_section(Config, data, CONFIG_NAME), gates=gates)
    names = [getattr(config.branches, f.name) for f in fields(Branches)]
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
        result = subprocess.run(
            [*command, *args], check=False, cwd=self.root, capture_output=True, text=True,
            encoding="utf-8", errors="surrogateescape",
            env={**os.environ, "GIT_LITERAL_PATHSPECS": "1"},
        )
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

    def unmerged(self) -> list[str]:
        return self.paths("diff", "--name-only", "--diff-filter=U", "-z")

    def tracked_changes(self) -> list[str]:
        return self.lines("status", "--porcelain", "--untracked-files=no")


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


class Workbench:
    def __init__(self, git: Git, config: Config) -> None:
        self.git = git
        self.config = config
        common = Path(git.out("rev-parse", "--path-format=absolute", "--git-common-dir"))
        cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
        key = hashlib.sha256(os.fsencode(common)).hexdigest()[:8]
        name = common.parent.name if common.name == ".git" else common.name
        self.cache = cache / "fork-workbench" / f"{name}-{key}"

    @classmethod
    def open(cls, start: Path) -> Workbench:
        found = Git(start).run("rev-parse", "--show-toplevel", check=False)
        if found.returncode != 0:
            raise WorkbenchError(f"{start} is not inside a Git working tree")
        root = Path(found.stdout.rstrip("\n"))
        path = root / CONFIG_NAME
        if not path.is_file():
            raise WorkbenchError(f"{path} not found")
        return cls(Git(root), parse_config(path.read_text(encoding="utf-8")))

    # ── Branches and worktrees ──

    def require(self, name: str) -> str:
        sha = self.git.branch(name)
        if sha is None:
            raise WorkbenchError(f"branch {name!r} does not exist")
        return sha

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
        if self.git.branch(branch) != old:
            raise WorkbenchError(f"{branch} moved while this command was running; run it again")
        result = holder.run("reset", "--keep", new, check=False)
        if result.returncode != 0:
            raise WorkbenchError(
                f"{branch} is checked out in {holder.root} with changes that this would overwrite. "
                f"Commit or stash them first.\n{result.stderr.strip()}"
            )

    @contextlib.contextmanager
    def temporary_checkout(self, commit: str) -> Iterator[Git]:
        self.cache.mkdir(parents=True, exist_ok=True)
        path = Path(tempfile.mkdtemp(prefix="tmp-", dir=self.cache))
        try:
            self.git.run("worktree", "add", "--quiet", "--detach", str(path), commit, quiet_hooks=True)
            yield Git(path)
        finally:
            self.git.run("worktree", "remove", "--force", str(path), check=False)
            shutil.rmtree(path, ignore_errors=True)
            self.git.run("worktree", "prune", check=False)

    # ── Gates ──

    def check_gate_names(self, skip: Sequence[str]) -> None:
        if not self.config.gates:
            raise WorkbenchError(
                f"no gates are configured, so nothing would be checked. Add [[gate]] sections to {CONFIG_NAME}."
            )
        unknown = set(skip) - {g.name for g in self.config.gates}
        if unknown:
            raise WorkbenchError(f"--skip names no configured gate: {', '.join(sorted(unknown))}")

    def run_gates(self, tree: Git, skip: Sequence[str] = (), stop_after: str | None = None) -> GateReport:
        """Run the gates in order, stopping at the first blocking failure."""
        report = GateReport()
        for gate in self.config.gates:
            if gate.name in skip:
                say(f"-- gate {gate.name}: SKIPPED")
                report.skipped.append(gate.name)
                continue
            say(f"-- gate {gate.name}: {gate.run}")
            began = time.monotonic()
            problem = run_command(gate, tree.root, self.git.root)
            if problem is None and (changed := tree.tracked_changes()):
                # A gate such as `npm install` that rewrites the lockfile would otherwise
                # pass on a tree that differs from the commit being promoted.
                problem = "changed tracked files: " + ", ".join(c[3:] for c in changed[:5])
                tree.run("reset", "--hard", "--quiet", quiet_hooks=True)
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
        return report

    def gates(self, revision: str, skip: Sequence[str]) -> int:
        self.check_gate_names(skip)
        commit = self.git.commit(revision)
        if commit is None:
            raise WorkbenchError(f"{revision!r} is not a commit")
        say(f"Checking {self.git.short(commit)} in a clean checkout")
        with self.temporary_checkout(commit) as tree:
            report = self.run_gates(tree, skip)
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
        fetched = self.git.run("fetch", "--quiet", "--no-tags", self.config.upstream_remote, wanted, check=False)
        commit = self.git.commit("FETCH_HEAD") if fetched.returncode == 0 else self.git.commit(wanted)
        if commit is None:
            raise WorkbenchError(f"upstream has no branch, tag or commit {wanted!r}")
        return commit

    def sync(self, args: argparse.Namespace) -> int:
        c = self.config
        self.check_gate_names(args.skip)
        integration = self.require(c.branches.integration)
        staged = Staged(self, "sync", c.branches.integration)
        if args.abort:
            return staged.abort()
        if args.resume:
            return self.finish_sync(staged, integration, staged.resume(integration), args)

        staged.require_unused()
        target = self.resolve_upstream(args.to)
        mirror = self.git.branch(c.branches.mirror)
        # With --to, the mirror may already be past the target. It stays where it is then.
        if mirror is None or not self.git.is_ancestor(target, mirror):
            if mirror and not self.git.is_ancestor(mirror, target) and not args.allow_rewrite:
                raise WorkbenchError(
                    f"{c.branches.mirror} ({self.git.short(mirror)}) is not part of the history of "
                    f"{self.git.short(target)}. Either upstream rewrote its history or something was "
                    f"committed to {c.branches.mirror}. Compare the two, then use --allow-rewrite to accept."
                )
            self.move_branch(c.branches.mirror, target, mirror)
        if self.git.is_ancestor(target, integration):
            say(f"{c.branches.integration} already contains upstream {self.git.short(target)}.")
            if args.push:
                self.push_mirror()
            return 0

        count = self.git.count(target, f"^{integration}")
        say(f"Merging {plural(count, 'upstream commit')} up to {self.git.short(target)}")
        dropped = self.upstream_changes_to_protected(integration, target)
        if dropped:
            say(f"Keeping the fork's version of protected files that upstream changed: {', '.join(dropped)}")
        subject = f"Merge upstream {self.git.short(target)} into {c.branches.integration}"
        conflicts = staged.merge(integration, target, subject, c.protected)
        if conflicts:
            raise WorkbenchError(staged.conflict_help(conflicts))
        return self.finish_sync(staged, integration, target, args)

    def upstream_changes_to_protected(self, integration: str, target: str) -> list[str]:
        base = self.git.run("merge-base", integration, target, check=False)
        if base.returncode != 0 or not self.config.protected:
            return []
        return self.git.paths(
            "diff", "--name-only", "-z", base.stdout.split()[0], target, "--", *self.config.protected
        )

    def finish_sync(self, staged: Staged, integration: str, target: str, args: argparse.Namespace) -> int:
        c = self.config
        if not args.allow_deletions:
            self.guard_deletions(staged, integration)
        report = self.run_gates(staged.tree, args.skip)
        if report.failed:
            if not args.no_compare:
                self.explain_failure(report.failed, target, args.skip)
            raise WorkbenchError(staged.failure_help(report.failed))
        head = staged.promote(integration)
        say(f"{c.branches.integration} is now {self.git.short(head)} ({report.summary()})")
        tag = None
        if report.skipped:
            warn("no LKG tag was made, because a gate was skipped")
        else:
            tag = self.tag_known_good(head, target, report)
        if args.push:
            self.push(c.branches.integration, tag)
            self.push_mirror()
        return 0

    def guard_deletions(self, staged: Staged, before: str) -> None:
        c = self.config
        deleted = staged.tree.paths("diff", "--name-only", "--diff-filter=D", "-M", "-z", before, "HEAD")
        total = len(self.git.paths("ls-tree", "-r", "--name-only", "-z", before))
        if len(deleted) > c.max_deleted_files or len(deleted) * 100 > c.max_deleted_percent * total:
            raise WorkbenchError(
                f"this merge deletes {len(deleted)} of {plural(total, 'file')}, more than {CONFIG_NAME} allows. "
                f"Nothing was promoted. Inspect {staged.path}, then accept it with "
                f"'sync --continue --allow-deletions' or drop it with 'sync --abort'."
            )

    def explain_failure(self, gate: str, target: str, skip: Sequence[str]) -> None:
        """Run the failing gate on unmodified upstream, to say whose failure it is."""
        say(f"Running the gates on unmodified upstream {self.git.short(target)} for comparison")
        with self.temporary_checkout(target) as tree:
            report = self.run_gates(tree, skip, stop_after=gate)
        if report.failed == gate:
            say(f"RESULT: {gate} also fails on unmodified upstream. The cause is upstream.")
        elif report.failed:
            say(f"RESULT: upstream alone already fails at {report.failed}, so {gate} could not be compared.")
        else:
            say(f"RESULT: {gate} passes on unmodified upstream. The cause is in the fork's own changes.")

    def tag_known_good(self, commit: str, upstream: str, report: GateReport) -> str:
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        tag, number = f"LKG-{stamp}", 1
        while self.git.commit(f"refs/tags/{tag}"):
            number += 1
            tag = f"LKG-{stamp}-{number}"
        self.git.run("tag", "-a", tag, commit, "-m", f"Last known good\n\nUpstream: {upstream}\nGates {report.summary()}")
        say(f"Tagged {tag}")
        return tag

    def push(self, branch: str, tag: str | None) -> None:
        refs = [f"refs/heads/{branch}"] + ([f"refs/tags/{tag}"] if tag else [])
        self.git.run("push", "--atomic", self.config.origin_remote, *refs)
        say(f"Pushed {branch}" + (f" and {tag}" if tag else ""))

    def push_mirror(self) -> None:
        """Contribution branches start from the published mirror, so it has to follow.
        A token without the workflow scope cannot push upstream's workflow changes;
        that must not undo a sync that is already published."""
        mirror = self.config.branches.mirror
        result = self.git.run(
            "push", "--force-with-lease", self.config.origin_remote, f"refs/heads/{mirror}", check=False
        )
        if result.returncode == 0:
            say(f"Pushed {mirror}")
        else:
            warn(f"{mirror} was NOT pushed, so the copy on {self.config.origin_remote} is stale:\n{result.stderr.strip()}")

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
        name = self.config.branches.integration
        tags = self.known_good()
        if args.list:
            for tag, sha in tags:
                say(f"{tag}  {self.git.out('log', '-1', '--format=%h %cs %s', sha)}")
            return 0
        current = self.require(name)
        if args.tag:
            chosen = next(((t, s) for t, s in tags if t == args.tag), None)
            if chosen is None:
                raise WorkbenchError(f"there is no tag {args.tag!r}; see rollback --list")
        else:
            # The newest tag usually marks the sync being undone, so skip the current commit.
            # Take the nearest tag in the history: names and dates can both mislead.
            earlier = [(t, s) for t, s in tags if s != current and self.git.is_ancestor(s, current)]
            if not earlier:
                raise WorkbenchError(f"no LKG tag is older than the current {name}")
            chosen = min(earlier, key=lambda pair: self.git.count(current, f"^{pair[1]}"))
        tag, target = chosen
        say(f"{name}: {self.git.out('log', '-1', '--format=%h %s', current)}")
        say(f"  to {tag}: {self.git.out('log', '-1', '--format=%h %s', target)}")
        say(f"  removes {plural(self.git.count(current, f'^{target}'), 'commit')}")
        if not args.yes:
            if not sys.stdin.isatty():
                raise WorkbenchError("add --yes to confirm when there is no terminal")
            if input("Type 'yes' to continue: ") != "yes":
                say("Nothing was changed.")
                return 1
        self.move_branch(name, target, current)
        say(f"{name} is now at {tag}. To undo: git branch -f {name} {self.git.short(current)}")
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
            source, sink = self.git.commit(ref), self.git.branch(target)
            if source is None or sink is None:
                say(f"{label} -> {target}: missing {label if source is None else target}")
            else:
                say(f"{label} -> {target}: {plural(self.git.count(source, f'^{sink}'), 'commit')} waiting")
        tags = self.known_good()
        say(f"newest LKG: {tags[0][0] if tags else 'none'}")
        say(f"gates: {', '.join(g.name for g in c.gates) or 'NONE CONFIGURED'}")
        staged = Staged(self, "sync", b.integration)
        if staged.exists():
            say(f"a sync is waiting in {staged.path}")
        return 0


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
        self.tree = Git(self.path)

    def exists(self) -> bool:
        return self.git.branch(self.branch) is not None

    def require_unused(self) -> None:
        if self.exists():
            raise WorkbenchError(
                f"a {self.operation} is already waiting in {self.path}. "
                f"Finish it with '{self.operation} --continue' or drop it with '{self.operation} --abort'."
            )

    def remove(self) -> None:
        self.git.run("worktree", "remove", "--force", str(self.path), check=False)
        shutil.rmtree(self.path, ignore_errors=True)
        self.git.run("worktree", "prune")
        if self.exists():
            self.git.run("branch", "--quiet", "-D", self.branch)

    def abort(self) -> int:
        if not self.exists():
            say(f"No {self.operation} is in progress.")
            return 0
        self.remove()
        say(f"Dropped the waiting {self.operation}. {self.target} was not touched.")
        return 0

    def merge(self, base: str, source: str, message: str, protected: Sequence[str]) -> list[str]:
        """Merge source into base. Returns the conflicting paths, or commits and returns none."""
        self.bench.cache.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(self.path, ignore_errors=True)
        self.git.run("worktree", "prune")
        try:
            self.git.run("worktree", "add", "--quiet", "-b", self.branch, str(self.path), base, quiet_hooks=True)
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
            self.git.run("worktree", "prune")
            self.git.run("worktree", "add", "--quiet", str(self.path), self.branch, quiet_hooks=True)
        merging = self.tree.run("rev-parse", "--verify", "--quiet", "MERGE_HEAD", check=False).returncode == 0
        if merging or self.tree.tracked_changes():
            raise WorkbenchError(f"{self.path} has uncommitted work. Resolve it, 'git add' it and 'git commit' it there.")
        head = self.require_head()
        if not self.git.is_ancestor(base, head):
            raise WorkbenchError(f"{self.target} has moved since; use '{self.operation} --abort' and start again")
        first = self.git.lines("rev-list", "--first-parent", "--reverse", f"{base}..{head}")[:1]
        source = self.git.commit(f"{first[0]}^2") if first else None
        if source is None:
            raise WorkbenchError(f"{self.path} does not hold a merge; use '{self.operation} --abort' and start again")
        return source

    def require_head(self) -> str:
        """The staged commit. The worktree must still be on the staging branch, or the
        gates would test one commit while another is promoted."""
        head = self.tree.out("rev-parse", "HEAD")
        if head != self.git.branch(self.branch):
            raise WorkbenchError(f"{self.path} is no longer on {self.branch}; check that branch out there")
        return head

    def promote(self, base: str) -> str:
        head = self.require_head()
        self.bench.move_branch(self.target, head, base)
        self.remove()
        return head

    def conflict_help(self, conflicts: list[str]) -> str:
        return (
            f"{plural(len(conflicts), 'file')} in conflict:\n"
            + "".join(f"  {path}\n" for path in conflicts)
            + f"{self.target} was not touched. Resolve and commit in {self.path},\n"
            f"then run '{self.operation} --continue', or drop it with '{self.operation} --abort'."
        )

    def failure_help(self, gate: str) -> str:
        return (
            f"gate {gate} failed. {self.target} was not touched. Commit a fix in {self.path},\n"
            f"then run '{self.operation} --continue', or drop it with '{self.operation} --abort'."
        )


def merge_commit(tree: Git, base: str, source: str, message: str, protected: Sequence[str] = ()) -> list[str]:
    """Merge source into the checked-out commit, keeping protected paths as they are in base.

    Protected paths are put back before conflicts are counted: the fork's version wins
    there in any case, so a conflict in one of them is not a question for the user."""
    result = tree.run(
        "-c", "rerere.enabled=true", "-c", "rerere.autoupdate=true",
        "merge", "--no-ff", "--no-commit", "-m", message, source, check=False, quiet_hooks=True,
    )
    if tree.run("rev-parse", "--verify", "--quiet", "MERGE_HEAD", check=False).returncode != 0:
        raise WorkbenchError(f"git merge {source} failed:\n{(result.stderr or result.stdout).strip()}")
    for line in (result.stdout + result.stderr).splitlines():
        if "previous resolution" in line:
            say(f"{line} Check that it still fits.")
    for path in protected:
        tree.run("rm", "-r", "-f", "--quiet", "--ignore-unmatch", "--", path)
        if tree.paths("ls-tree", "-r", "--name-only", "-z", base, "--", path):
            tree.run("checkout", "--quiet", base, "--", path)
    conflicts = tree.unmerged()
    if not conflicts:
        tree.run("commit", "--quiet", "--allow-empty", "-m", message, quiet_hooks=True)
    return conflicts


def run_command(gate: Gate, cwd: Path, root: Path) -> str | None:
    """Run a gate with its output shown as it comes. Returns the problem, or None."""
    process = subprocess.Popen(
        gate.run, shell=True, cwd=cwd, stdin=subprocess.DEVNULL, start_new_session=True,
        env={**os.environ, "WORKBENCH_ROOT": str(root)},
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
    state = parser.add_mutually_exclusive_group()
    state.add_argument("--continue", dest="resume", action="store_true", help="check and promote a repaired merge")
    state.add_argument("--abort", action="store_true", help="drop a waiting merge")
    parser.add_argument("--skip", action="append", default=[], metavar="GATE", help="leave out a gate (repeatable)")
    parser.add_argument("--push", action="store_true", help="push the result to the origin remote")


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Maintain a fork whose changes are meant to go upstream.")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("status", help="show how far each branch is behind the one before it")

    gates = commands.add_parser("gates", help="run the gates on a clean checkout of a commit")
    gates.add_argument("revision", nargs="?", default="HEAD")
    gates.add_argument("--skip", action="append", default=[], metavar="GATE", help="leave out a gate (repeatable)")

    sync = commands.add_parser("sync", help="merge new upstream commits into integration, if the gates pass")
    add_staged_options(sync)
    sync.add_argument("--to", metavar="REF", help="stop at this upstream tag, branch or commit")
    sync.add_argument("--allow-deletions", action="store_true", help="accept a merge that deletes many files")
    sync.add_argument("--allow-rewrite", action="store_true", help="accept rewritten upstream history")
    sync.add_argument("--no-compare", action="store_true", help="do not rerun a failing gate on plain upstream")

    rollback = commands.add_parser("rollback", help="return integration to an earlier LKG tag")
    rollback.add_argument("--tag", help="the tag to return to (default: the newest one before the current commit)")
    rollback.add_argument("--list", action="store_true", help="list the LKG tags")
    rollback.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    return parser


def dispatch(args: argparse.Namespace) -> int:
    bench = Workbench.open(Path.cwd())
    match args.command:
        case "status":
            return bench.status()
        case "gates":
            return bench.gates(args.revision, args.skip)
        case "sync":
            return bench.sync(args)
        case "rollback":
            return bench.rollback(args)
    raise AssertionError(args.command)


def main(argv: Sequence[str] | None = None) -> int:
    for name in REPOSITORY_VARIABLES:
        os.environ.pop(name, None)
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="backslashreplace")  # A file name need not be valid text.
    args = make_parser().parse_args(argv)
    try:
        return dispatch(args)
    except WorkbenchError as error:
        print(f"error: {error}", file=sys.stderr, flush=True)
        return 1
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr, flush=True)
        return 130


if __name__ == "__main__":
    sys.exit(main())
