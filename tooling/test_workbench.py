#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 James Manring. The license text is in docs/fork/LICENSE.
"""End-to-end tests: every case runs workbench.py on real, throwaway repositories.

    python3 tooling/test_workbench.py                     all tests
    python3 tooling/test_workbench.py SyncTest            one class
    python3 tooling/test_workbench.py SyncTest.test_conflict_is_repaired_and_continued
"""

import ast
import functools
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from dataclasses import fields
from pathlib import Path

import workbench

TOOL = Path(__file__).resolve().with_name("workbench.py")

CONFIG = """
protected = ["README.md", "fork/"]
max_deleted_files = 5

[[gate]]
name = "build"
run = "test ! -e broken-build"

[[gate]]
name = "test"
run = "test ! -e broken-test"
"""


class ForkCase(unittest.TestCase):
    """An upstream repository, a fork of it with the workbench branches, and an origin."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="workbench-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        kept = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "XDG_"))}
        self.env = {
            **kept,
            "HOME": str(self.tmp),
            "XDG_CACHE_HOME": str(self.tmp / "cache"),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": str(self.tmp / "gitconfig"),
        }
        (self.tmp / "gitconfig").write_text(
            "[user]\nname = T\nemail = t@example.invalid\n[init]\ndefaultBranch = main\n[advice]\ndetachedHead = false\n"
        )
        self.up, self.fork, self.origin = self.tmp / "up", self.tmp / "fork", self.tmp / "origin.git"
        self.git("init", "-q", str(self.up), cwd=self.tmp)
        self.upstream({"app.txt": "1\n", "README.md": "upstream\n", "keep.txt": "keep\n"}, "first")
        self.git("clone", "-q", "-o", "upstream", str(self.up), str(self.fork), cwd=self.tmp)
        self.git("init", "-q", "--bare", str(self.origin), cwd=self.tmp)
        self.git("remote", "add", "origin", str(self.origin))
        self.git("branch", "upstream-mirror")
        self.git("switch", "-q", "-c", "integration")
        self.commit({"workbench.toml": CONFIG, "README.md": "fork\n", "fork/notes.txt": "mine\n"}, "fork files")
        self.git("branch", "develop")

    # ── Helpers ──

    def git(self, *args: str, cwd: Path | None = None, check: bool = True, env: dict[str, str] | None = None) -> str:
        result = subprocess.run(
            ["git", *args], cwd=cwd or self.fork, env=env or self.env, capture_output=True, text=True, check=False
        )
        if check and result.returncode:
            raise AssertionError(f"git {args}: {result.stderr}")
        return result.stdout.strip()

    def commit(self, files: dict[str, str | None], message: str, cwd: Path | None = None) -> str:
        """Write files (None deletes one) and commit them."""
        root = cwd or self.fork
        for name, text in files.items():
            path = root / name
            if text is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
        self.git("add", "-A", cwd=root)
        self.git("commit", "-q", "-m", message, cwd=root)
        return self.git("rev-parse", "HEAD", cwd=root)

    def upstream(self, files: dict[str, str | None], message: str = "upstream change") -> str:
        return self.commit(files, message, self.up)

    def upstream_index(self, files: dict[str, str], message: str = "upstream change") -> str:
        """Commit files to upstream through a temporary index, without a checkout. A file system
        that ignores case cannot hold two paths that differ only in case, and git can."""
        index = {**self.env, "GIT_INDEX_FILE": str(self.tmp / "upstream-index")}
        self.git("read-tree", "HEAD", cwd=self.up, env=index)
        for name, text in files.items():
            blob = subprocess.run(
                ["git", "hash-object", "-w", "--stdin"], cwd=self.up, env=self.env,
                input=text, capture_output=True, text=True, check=True,
            ).stdout.strip()
            self.git("update-index", "--add", "--cacheinfo", f"100644,{blob},{name}", cwd=self.up, env=index)
        tree = self.git("write-tree", cwd=self.up, env=index)
        commit = self.git("commit-tree", tree, "-p", "HEAD", "-m", message, cwd=self.up)
        self.git("update-ref", "HEAD", commit, cwd=self.up)
        return commit

    def configure(self, text: str) -> None:
        self.commit({"workbench.toml": textwrap.dedent(text)}, "configure")

    def tool(self, *args: str, cwd: Path | None = None, env: dict[str, str] | None = None, stdin: str = "") -> tuple[int, str]:
        result = subprocess.run(
            [sys.executable, str(TOOL), *args], cwd=cwd or self.fork, env={**self.env, **(env or {})},
            input=stdin, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=False, timeout=60,
        )
        self.assertNotIn("Traceback", result.stdout)
        return result.returncode, result.stdout

    def ok(self, *args: str, **kwargs) -> str:
        code, output = self.tool(*args, **kwargs)
        self.assertEqual(code, 0, output)
        return output

    def fails(self, *args: str, **kwargs) -> str:
        code, output = self.tool(*args, **kwargs)
        self.assertEqual(code, 1, output)
        return output

    def sha(self, name: str) -> str:
        return self.git("rev-parse", "--verify", f"{name}^{{commit}}")

    def show(self, name: str) -> str:
        return self.git("show", name)

    def tags(self) -> list[str]:
        return self.git("tag", "-l", "LKG-*").splitlines()

    def staged(self, operation: str = "sync") -> Path:
        return next((self.tmp / "cache" / "fork-workbench").glob(f"fork-*/{operation}"))

    def assert_no_leftovers(self) -> None:
        self.assertEqual(self.git("branch", "--list", "workbench/*"), "")
        self.assertEqual(len(self.git("worktree", "list").splitlines()), 1)


class SyncTest(ForkCase):
    def test_clean_sync_promotes_and_tags(self) -> None:
        new = self.upstream({"app.txt": "2\n"})
        self.ok("sync")
        self.assertEqual(self.show("integration:app.txt"), "2")
        self.assertEqual(self.sha("upstream-mirror"), new)
        self.assertEqual(self.sha(self.tags()[0]), self.sha("integration"))
        self.assertIn(new, self.git("tag", "-l", "--format=%(contents)", "LKG-*"))
        self.assertEqual((self.fork / "app.txt").read_text(), "2\n")
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assert_no_leftovers()

    def test_nothing_new(self) -> None:
        before = self.sha("integration")
        self.assertIn("already contains", self.ok("sync"))
        self.assertEqual(self.sha("integration"), before)
        self.assertEqual(self.tags(), [])

    def test_the_users_checkout_is_left_alone(self) -> None:
        self.git("switch", "-q", "develop")
        (self.fork / "app.txt").write_text("unsaved work\n")
        self.upstream({"app.txt": "2\n"})
        self.ok("sync")
        self.assertEqual(self.git("branch", "--show-current"), "develop")
        self.assertEqual((self.fork / "app.txt").read_text(), "unsaved work\n")
        self.assertEqual(self.show("integration:app.txt"), "2")

    def test_uncommitted_changes_on_integration_are_never_overwritten(self) -> None:
        (self.fork / "app.txt").write_text("unsaved work\n")
        before = self.sha("integration")
        self.upstream({"app.txt": "2\n"})
        self.assertIn("Commit, stash or move", self.fails("sync"))
        self.assertEqual((self.fork / "app.txt").read_text(), "unsaved work\n")
        self.assertEqual(self.sha("integration"), before)
        self.git("checkout", "app.txt")
        self.ok("sync", "--continue")
        self.assertEqual(self.show("integration:app.txt"), "2")

    def test_an_untracked_file_is_never_overwritten(self) -> None:
        (self.fork / "new.txt").write_text("mine\n")
        self.upstream({"new.txt": "theirs\n"})
        self.fails("sync")
        self.assertEqual((self.fork / "new.txt").read_text(), "mine\n")

    def test_upstream_cannot_add_a_protected_path_in_other_case(self) -> None:
        self.commit({
            "Fork/own.txt": "the fork's own choice\n",
            "workbench.toml": CONFIG.replace('"fork/"', '"fork/", "workbench.toml"'),
        }, "own")
        self.upstream_index({"Workbench.toml": "x\n", "FORK/notes.txt": "x\n", "readme.MD/x": "x\n", "Forklift.txt": "x\n"})
        self.assertIn("Workbench.toml", self.ok("sync"))
        tree = set(self.git("ls-tree", "-r", "--name-only", "integration").splitlines())
        fixed = {"Forklift.txt", "README.md", "app.txt", "fork/notes.txt", "keep.txt", "workbench.toml"}
        # On a file system that ignores case (macOS), Fork/ from the fork and the protected fork/
        # are one directory, so the fork's own file is there under the protected spelling.
        self.assertIn(tree, (fixed | {"Fork/own.txt"}, fixed | {"fork/own.txt"}))
        self.upstream_index({"Workbench.toml": "y\n"})
        self.ok("sync")
        self.assertNotIn("Workbench.toml", self.git("ls-tree", "-r", "--name-only", "integration"))

    def test_a_protected_file_upstream_turns_into_a_folder_is_settled(self) -> None:
        """A protected path at the top of which upstream and the fork disagree is not a question
        for the user: the fork's version wins there, whatever shape upstream gave the name."""
        self.upstream({"README.md": None})
        self.upstream_index({"README.md/x": "x\n"})
        self.ok("sync")
        self.assertEqual(self.git("ls-tree", "--name-only", "integration", "--", "README.md"), "README.md")
        self.assertEqual(self.show("integration:README.md"), "fork")
        self.assert_no_leftovers()

    def test_a_protected_folder_upstream_turns_into_a_file_is_settled(self) -> None:
        self.upstream({"fork": "upstream made this a file\n"})
        self.ok("sync")
        self.assertEqual(self.git("ls-tree", "-r", "--name-only", "integration", "--", "fork").split(), ["fork/notes.txt"])
        self.assert_no_leftovers()

    def test_a_conflict_in_a_file_named_like_a_moved_one_reaches_the_user(self) -> None:
        self.commit({"README.md~old": "fork\n"}, "keep the old text")
        self.upstream({"README.md~old": "upstream\n"})
        before = self.sha("integration")
        self.assertIn("  README.md~old\n", self.fails("sync"))
        self.assertEqual(self.sha("integration"), before)

    def test_an_ignored_file_is_never_overwritten(self) -> None:
        self.commit({".gitignore": "local.env\n"}, "ignore")
        (self.fork / "local.env").write_text("mine\n")
        before = self.sha("integration")
        self.upstream({"local.env": "theirs\n"})
        self.fails("sync")
        self.assertEqual((self.fork / "local.env").read_text(), "mine\n")
        self.assertEqual(self.sha("integration"), before)

    def test_what_is_staged_stays_staged(self) -> None:
        (self.fork / "keep.txt").write_text("staged\n")
        self.git("add", "keep.txt")
        (self.fork / "keep.txt").write_text("edited since\n")
        self.upstream({"app.txt": "2\n"})
        self.ok("sync")
        self.assertEqual(self.show(":keep.txt"), "staged")
        self.assertEqual((self.fork / "keep.txt").read_text(), "edited since\n")

    def test_unreachable_upstream_is_a_failure(self) -> None:
        self.git("remote", "set-url", "upstream", str(self.tmp / "gone"))
        self.assertIn("fetch", self.fails("sync"))

    def test_failing_gate_blocks_and_blames_upstream(self) -> None:
        before = self.sha("integration")
        self.upstream({"broken-test": "x\n"})
        output = self.fails("sync")
        self.assertIn("also fails on unmodified upstream", output)
        self.assertEqual(self.sha("integration"), before)
        self.assertEqual(self.tags(), [])

    def test_failing_gate_blames_the_fork(self) -> None:
        self.configure(CONFIG.replace("test ! -e broken-test", "! grep -q 2 app.txt || ! test -e fork/notes.txt"))
        self.upstream({"app.txt": "2\n"})
        self.assertIn("in the fork's own changes", self.fails("sync"))

    def test_failed_gate_is_repaired_and_continued(self) -> None:
        self.upstream({"broken-test": "x\n"})
        self.fails("sync")
        self.assertIn("already waiting", self.fails("sync"))
        self.commit({"broken-test": None}, "repair", self.staged())
        self.ok("sync", "--continue")
        self.assertNotIn("broken-test", self.git("ls-tree", "--name-only", "integration"))
        self.assertEqual(len(self.tags()), 1)
        self.assert_no_leftovers()

    def test_no_hook_runs_while_protected_files_are_put_back(self) -> None:
        hook = self.fork / ".git/hooks/post-checkout"
        hook.write_text(f"#!/bin/sh\necho ran >> {self.tmp}/ran\n")
        hook.chmod(0o755)
        self.upstream({"README.md": "upstream's\n"})
        self.ok("sync")
        self.assertFalse((self.tmp / "ran").exists())
        self.assertEqual(self.git("show", "integration:README.md"), "fork")

    def test_a_failed_gate_moves_no_branch_of_the_user(self) -> None:
        self.configure("[[gate]]\nname = \"other\"\nrun = \"git checkout --quiet --detach workbench/sync~1 && false\"\n")
        self.upstream({"app.txt": "2\n"})
        develop = self.sha("develop")
        self.fails("sync", "--no-compare")
        self.assertEqual(self.sha("develop"), develop)
        self.assertEqual(len(self.tags()), 0)

    def test_a_gate_cannot_pass_on_a_file_that_was_never_added(self) -> None:
        self.configure(CONFIG.replace("test ! -e broken-test", "test -e marker"))
        self.upstream({"app.txt": "2\n"})
        self.fails("sync")
        (self.staged() / "marker").write_text("here but untracked\n")
        self.assertIn("uncommitted work", self.fails("sync", "--continue"))
        self.assertIn("marker", self.fails("sync", "--continue"))
        self.assertIn("marker", self.fails("gates"))
        self.assertNotIn("marker", self.git("ls-tree", "--name-only", "integration"))
        self.assertNotIn("marker", self.git("ls-tree", "--name-only", "upstream-mirror"))

    def test_a_failure_of_a_gate_for_the_fork_alone_is_not_blamed_on_upstream(self) -> None:
        self.configure(CONFIG + '[[gate]]\nname = "name"\nrun = "! git grep oldname -- app.txt"\nfork_only = true\n')
        self.upstream({"app.txt": "oldname\n"})
        output = self.fails("sync")
        self.assertIn("RESULT: name checks what only the fork has", output)
        self.assertNotIn("unmodified upstream", output)

    def test_what_a_failed_gate_leaves_behind_does_not_block_the_repair(self) -> None:
        self.configure(CONFIG.replace("test ! -e broken-test", "test ! -e broken-test || { echo x | tee -a keep.txt > gate.log; exit 1; }"))
        self.upstream({"broken-test": "x\n"})
        output = self.fails("sync", "--no-compare")
        self.assertIn("exit status 1", output)
        self.assertNotIn("another commit", output)
        self.git("rm", "-q", "broken-test", cwd=self.staged())
        self.git("commit", "-q", "-m", "repair", cwd=self.staged())
        self.ok("sync", "--continue")
        self.assertEqual(self.show("integration:keep.txt"), "keep")
        self.assert_no_leftovers()

    def test_continue_runs_the_gates_again(self) -> None:
        self.upstream({"broken-test": "x\n"})
        self.fails("sync")
        self.assertIn("gate test failed", self.fails("sync", "--continue"))

    def test_a_sync_ends_with_the_way_into_develop(self) -> None:
        self.upstream({"app.txt": "2\n"})
        command = re.findall(r"(?m)^To take it into develop: (.+)$", self.ok("sync"))
        self.assertEqual(subprocess.run(["bash", "-c", *command], cwd=self.fork, env=self.env, capture_output=True, check=False).returncode, 0)
        self.assertEqual(self.show("develop:app.txt").strip(), "2")

    def test_a_repaired_sync_names_the_look_that_finds_a_stray_patch(self) -> None:
        self.git("switch", "-q", "integration")
        self.commit({"app.txt": "ours\n"}, "Name the fork")
        self.upstream({"app.txt": "theirs\n"})
        self.assertIn("NEVER put the code of a patch in here", self.fails("sync"))
        self.commit({"app.txt": "ours\n", "patch.txt": "code of a patch\n"}, "Merge", self.staged())
        look = re.findall(r"Check your repair: '(git diff [^']+)'", self.ok("sync", "--continue"))
        shown = subprocess.run(["bash", "-c", *look], cwd=self.fork, env=self.env, capture_output=True, text=True, check=False).stdout
        self.assertIn("+code of a patch", shown)

    def test_a_conflict_names_the_commits_behind_it(self) -> None:
        self.git("switch", "-q", "integration")
        self.commit({"app.txt": "ours\n"}, "Name the fork")
        self.upstream({"app.txt": "theirs\n"}, "Rework the app")
        self.upstream({"other.txt": "x\n"}, "Unrelated work")
        output = self.fails("sync")
        self.assertRegex(output, r"(?m)^  [0-9a-f]+ Rework the app$")
        self.assertNotIn("Unrelated work", output)
        self.assertNotIn("Name the fork", output)

    def test_conflict_is_repaired_and_continued(self) -> None:
        self.commit({"app.txt": "fork\n"}, "fork change")
        before = self.sha("integration")
        self.upstream({"app.txt": "2\n"})
        self.assertIn("  app.txt", self.fails("sync"))
        self.assertEqual(self.sha("integration"), before)
        self.assertIn("uncommitted work", self.fails("sync", "--continue"))
        self.commit({"app.txt": "both\n"}, "resolve", self.staged())
        self.ok("sync", "--continue")
        self.assertEqual(self.show("integration:app.txt"), "both")
        self.assert_no_leftovers()

    def test_recorded_resolution_is_reused(self) -> None:
        self.commit({"app.txt": "fork\n"}, "fork change")
        self.upstream({"app.txt": "2\n"})
        self.fails("sync")
        self.commit({"app.txt": "both\n"}, "resolve", self.staged())
        self.ok("sync", "--abort")
        self.assertIn("previous resolution", self.ok("sync"))
        self.assertEqual(self.show("integration:app.txt"), "both")

    def test_abort(self) -> None:
        before = self.sha("integration")
        self.upstream({"broken-test": "x\n"})
        self.fails("sync")
        self.ok("sync", "--abort")
        self.assertEqual(self.sha("integration"), before)
        self.assert_no_leftovers()

    def test_abort_names_a_commit_that_is_on_no_branch(self) -> None:
        self.upstream({"broken-test": "x\n"})
        self.fails("sync")
        self.git("checkout", "-q", "--detach", cwd=self.staged())
        repair = self.commit({"broken-test": None}, "repair in the wrong place", self.staged())
        self.assertIn(self.git("rev-parse", "--short", repair), self.ok("sync", "--abort"))
        self.assert_no_leftovers()

    def test_a_repair_that_changes_a_protected_file_is_named(self) -> None:
        """After a crash between the merge and the restore, the user commits upstream's version."""
        self.commit({"app.txt": "fork\n"}, "fork change")
        self.upstream({"app.txt": "2\n", "README.md": "upstream again\n"})
        self.fails("sync")
        self.git("checkout", "-q", "upstream/main", "--", "README.md", cwd=self.staged())
        self.commit({"app.txt": "both\n"}, "resolve", self.staged())
        output = self.ok("sync", "--continue")
        self.assertRegex(output, "protected files .* README.md")

    def test_a_second_run_does_not_touch_the_first(self) -> None:
        """The gate stands for another terminal: it runs while the sync is at work."""
        second = f"cd '{self.fork}' && ! '{sys.executable}' '{TOOL}' sync --abort"
        self.configure(f"[[gate]]\nname = \"second\"\nrun = \"\"\"{second}\"\"\"\n")
        self.upstream({"app.txt": "2\n"})
        self.assertIn("another sync is running", self.ok("sync"))
        self.assert_no_leftovers()

    def test_the_steps_printed_after_a_stop_can_be_run_as_they_are(self) -> None:
        for case in ("conflict", "gate"):
            with self.subTest(case):
                if case == "conflict":
                    self.commit({"app.txt": "fork\n", "tooling/workbench.py": TOOL.read_text()}, "fork change")
                    self.upstream({"app.txt": "2\n"})
                else:
                    self.upstream({"broken-test": "x\n"})
                output = self.fails("sync")
                steps = re.findall(r"^  \d\. (.+)$", output, re.MULTILINE)
                self.assertEqual(len(steps), 3, output)
                script = "\n".join([steps[0], "rm -f broken-test; echo both > app.txt", steps[1], steps[2]])
                done = subprocess.run(["bash", "-e", "-c", script], cwd=self.tmp, env=self.env, capture_output=True, text=True, check=False)
                self.assertEqual(done.returncode, 0, f"{script}\n{done.stdout}{done.stderr}")
                self.assert_no_leftovers()

    def test_a_repair_that_drops_the_changes_of_the_fork_is_reported(self) -> None:
        rest = "".join(f"line {n}\n" for n in range(9))
        repairs = {
            "upstream's file as it is": ("upstream {}\n" + rest, True),
            "upstream's text, and another change": ("upstream {}\n" + rest + "bug fix\n", True),
            "the fork's text": ("fork {}\n" + rest, False),
            "both": ("fork {0}\nupstream {0}\n" + rest, False),
            "something new": ("fork {0} on upstream {0}\n" + rest, False),
        }
        for number, (name, (repair, dropped)) in enumerate(repairs.items()):
            with self.subTest(name):
                self.git("config", "merge.conflictStyle", ("merge", "diff3")[number % 2])
                self.git("switch", "-q", "integration")
                self.commit({"app.txt": f"fork {number}\n" + rest}, "the fork's own text")
                self.upstream({"app.txt": f"upstream {number}\n" + rest})
                output = self.fails("sync")
                self.assertIn("Above ======= is the text of the fork, below it that of upstream", output)
                folder = Path(shlex.split(re.search(r"1\. (cd .+)", output)[1])[1])
                (folder / "app.txt").write_text(repair.format(number))
                subprocess.run(["git", "commit", "-q", "--all", "--no-edit"], cwd=folder, env=self.env, check=True)
                check = self.assertRegex if dropped else self.assertNotRegex
                check(self.ok("sync", "--continue"), f"passed(.|\n)*warning: .*lost its own text in app.txt:\n  fork {number}\nIf ")

    def test_a_repair_that_accepts_a_deletion_is_reported(self) -> None:
        self.git("switch", "-q", "integration")
        self.commit({"app.txt": "fork\n"}, "the fork's own text")
        self.upstream({"app.txt": None})
        folder = Path(shlex.split(re.search(r"1\. (cd .+)", self.fails("sync"))[1])[1])
        for command in (["git", "rm", "-q", "app.txt"], ["git", "commit", "-q", "--no-edit"]):
            subprocess.run(command, cwd=folder, env=self.env, check=True, capture_output=True)
        self.assertRegex(self.ok("sync", "--continue"), "warning: .*lost its own text in app.txt")

    def test_an_abandoned_merge_cannot_be_continued(self) -> None:
        self.commit({"app.txt": "fork\n"}, "fork change")
        self.upstream({"app.txt": "2\n"})
        self.fails("sync")
        self.git("merge", "--abort", cwd=self.staged())
        self.assertIn("does not hold a merge", self.fails("sync", "--continue"))

    def test_a_commit_off_the_staging_branch_is_not_promoted(self) -> None:
        self.upstream({"broken-test": "x\n"})
        self.fails("sync")
        self.git("checkout", "-q", "--detach", cwd=self.staged())
        self.commit({"broken-test": None}, "repair in the wrong place", self.staged())
        self.assertIn("no longer on workbench/sync", self.fails("sync", "--continue"))

    def test_continue_after_integration_moved(self) -> None:
        self.upstream({"broken-test": "x\n"})
        self.fails("sync")
        self.commit({"other.txt": "x\n"}, "moved")
        self.assertIn("has moved", self.fails("sync", "--continue"))

    def test_earlier_upstream_commit_after_a_bad_one(self) -> None:
        good = self.upstream({"app.txt": "2\n"})
        self.upstream({"broken-test": "x\n"})
        self.fails("sync")
        self.ok("sync", "--abort")
        self.ok("sync", "--to", good)
        self.assertEqual(self.show("integration:app.txt"), "2")
        self.assertIn("already contains", self.ok("sync", "--to", good))

    def test_sync_to_a_tag(self) -> None:
        self.upstream({"app.txt": "2\n"})
        self.git("tag", "v1", cwd=self.up)
        self.upstream({"app.txt": "3\n"})
        self.ok("sync", "--to", "v1")
        self.assertEqual(self.show("integration:app.txt"), "2")
        self.assertIn("no branch, tag or commit", self.fails("sync", "--to", "v9"))

    def test_a_name_of_the_fork_is_not_taken_for_one_of_upstream(self) -> None:
        wanted = self.upstream({"app.txt": "2\n"})
        self.upstream({"app.txt": "3\n"})
        self.git("switch", "-q", "-C", "main", "develop")
        self.commit({"mine.txt": "x\n"}, "release of the fork")
        self.git("tag", "v1")
        self.commit({"mine.txt": "y\n"}, "next release of the fork")
        self.git("switch", "-q", "integration")
        self.assertIn("no branch, tag or commit", self.fails("sync", "--to", "v1"))
        self.ok("sync", "--to", "main~1")
        self.assertEqual(self.sha("upstream-mirror"), wanted)

    def test_rewritten_upstream_needs_consent(self) -> None:
        self.git("commit", "-q", "--amend", "-m", "rewritten", cwd=self.up)
        self.upstream({"app.txt": "2\n"})
        before = self.sha("upstream-mirror")
        self.assertIn("rewrote its history", self.fails("sync"))
        self.assertEqual(self.sha("upstream-mirror"), before)

    def test_a_commit_on_the_mirror_is_not_published(self) -> None:
        clean = self.sha("upstream-mirror")
        self.git("switch", "-q", "upstream-mirror")
        self.commit({"mine.txt": "x\n"}, "made on the wrong branch")
        self.git("switch", "-q", "integration")
        stray = self.git("rev-parse", "--short", "upstream-mirror")
        self.assertIn("made on the wrong branch", self.fails("sync", "--push"))
        self.assertEqual(self.git("for-each-ref", cwd=self.origin), "")
        self.assertIn(stray, self.ok("sync", "--push", "--allow-rewrite"))
        self.assertEqual(self.sha("upstream-mirror"), clean)

    def test_mass_deletion_needs_consent(self) -> None:
        self.upstream({f"f{i}": f"{i}\n" for i in range(20)})
        self.ok("sync")
        before = self.sha("integration")
        self.upstream({f"f{i}": None for i in range(6)})
        self.assertIn("deletes 6 of", self.fails("sync"))
        self.assertEqual(self.sha("integration"), before)
        self.ok("sync", "--continue", "--allow-deletions")
        self.assertNotIn("f0", self.git("ls-tree", "--name-only", "integration").splitlines())

    def test_skipping_a_gate_makes_no_tag(self) -> None:
        self.upstream({"broken-test": "x\n"})
        self.assertIn("no LKG tag", self.ok("sync", "--skip", "test"))
        self.assertEqual(self.tags(), [])

    def test_push_publishes_integration_mirror_and_only_its_own_tag(self) -> None:
        self.git("tag", "private")
        self.upstream({"app.txt": "2\n"})
        self.ok("sync", "--push")
        refs = self.git("for-each-ref", "--format=%(refname:short)", cwd=self.origin).splitlines()
        self.assertEqual(sorted(refs), sorted(["integration", "upstream-mirror", *self.tags()]))

    def test_a_push_after_an_unpushed_sync_publishes_the_sync(self) -> None:
        new = self.upstream({"app.txt": "2\n"})
        self.ok("sync")
        self.ok("sync", "--push")
        self.assertEqual(self.git("rev-parse", "integration", cwd=self.origin), self.sha("integration"))
        self.assertEqual(self.git("rev-parse", "upstream-mirror", cwd=self.origin), new)

    def test_a_target_that_upstream_lacks_is_refused(self) -> None:
        self.commit({"fork/only.txt": "mine\n"}, "fork only")
        mirror = self.sha("upstream-mirror")
        self.assertIn("upstream has no branch, tag or commit 'develop'", self.fails("sync", "--to", "develop"))
        self.assertEqual(self.sha("upstream-mirror"), mirror)

    def test_an_unpublished_release_is_not_reported_as_pushed(self) -> None:
        self.ok("release", "--tag", "v1")
        self.assertIn("git push --atomic origin main", self.fails("release", "--tag", "v2", "--push"))

    def test_a_refused_mirror_is_a_failure(self) -> None:
        hook = self.origin / "hooks/update"
        hook.write_text("#!/bin/sh\ncase $1 in *mirror*) exit 1;; esac\n")
        hook.chmod(0o755)
        self.upstream({"app.txt": "2\n"})
        self.assertIn("upstream-mirror was NOT pushed", self.fails("sync", "--push"))
        self.assertEqual(self.git("rev-parse", "integration", cwd=self.origin), self.sha("integration"))

    def test_push_failure_is_a_failure(self) -> None:
        self.git("remote", "set-url", "origin", str(self.tmp / "gone"))
        self.upstream({"app.txt": "2\n"})
        self.fails("sync", "--push")

    def test_runs_correctly_from_a_hook(self) -> None:
        """Git exports GIT_DIR to hooks. It must not redirect the tool."""
        self.git("init", "-q", str(self.tmp / "decoy"), cwd=self.tmp)
        self.upstream({"app.txt": "2\n"})
        self.ok("sync", env={"GIT_DIR": str(self.tmp / "decoy/.git"), "GIT_WORK_TREE": str(self.tmp / "decoy")})
        self.assertEqual(self.show("integration:app.txt"), "2")


class WorktreeTest(ForkCase):
    """The worktree of a waiting merge, and those of the user, in unusual states."""

    def setUp(self) -> None:
        super().setUp()
        self.upstream({"broken-test": "x\n"})

    def test_continue_and_abort_from_inside_the_waiting_worktree(self) -> None:
        self.fails("sync")
        self.ok("sync", "--abort", cwd=self.staged())
        self.assert_no_leftovers()
        self.fails("sync")
        self.commit({"broken-test": None}, "repair", self.staged())
        self.assertIn("Pushed integration", self.ok("sync", "--continue", "--push", cwd=self.staged()))
        self.assert_no_leftovers()

    def test_abort_after_the_repository_or_the_cache_has_moved(self) -> None:
        self.fails("sync")
        self.ok("sync", "--abort", env={"XDG_CACHE_HOME": str(self.tmp / "other-cache")})
        self.assert_no_leftovers()
        self.fails("sync")
        self.fork = self.fork.rename(self.tmp / "renamed")
        self.ok("sync", "--abort")
        self.assert_no_leftovers()

    def test_abort_after_a_power_loss_during_the_checkout(self) -> None:
        self.fails("sync")
        self.git("worktree", "lock", "--reason", "initializing", str(self.staged()))
        self.ok("sync", "--abort")
        self.assert_no_leftovers()

    def test_a_worktree_on_a_disk_that_is_not_mounted_is_kept(self) -> None:
        other = self.tmp / "disk"
        self.git("worktree", "add", "-q", "--detach", str(other), "develop")
        mine = self.commit({"work.txt": "x\n"}, "work", other)
        other.rename(self.tmp / "unplugged")
        self.fails("sync")
        self.ok("sync", "--abort")
        (self.tmp / "unplugged").rename(other)
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=other), mine)

    def test_a_branch_checked_out_in_a_deleted_folder(self) -> None:
        self.git("worktree", "add", "-q", str(self.tmp / "gone"), "upstream-mirror")
        shutil.rmtree(self.tmp / "gone")
        self.assertIn("git worktree prune", self.fails("sync"))

    def test_work_on_a_renamed_staging_branch_is_kept(self) -> None:
        self.fails("sync")
        self.git("branch", "-m", "workbench/sync", "keep")
        work = self.staged() / "app.txt"
        work.write_text("unsaved work\n")
        self.assertIn("uncommitted work", self.fails("sync"))
        self.assertEqual(work.read_text(), "unsaved work\n")


class ProtectedTest(ForkCase):
    def test_conflict_in_a_protected_file_does_not_stop_the_sync(self) -> None:
        self.upstream({"README.md": "upstream 2\n"})
        self.assertIn("Keeping the fork's version of protected files that upstream changed: README.md", self.ok("sync"))
        self.assertEqual(self.show("integration:README.md"), "fork")

    def test_protected_directory(self) -> None:
        self.upstream({"fork/notes.txt": "theirs\n", "fork/added.txt": "theirs\n", "app.txt": "2\n"})
        self.ok("sync")
        self.assertEqual(self.git("ls-tree", "-r", "--name-only", "integration", "fork/"), "fork/notes.txt")
        self.assertEqual(self.show("integration:fork/notes.txt"), "mine")
        self.assertEqual(self.show("integration:app.txt"), "2")

    def test_protected_file_deleted_upstream(self) -> None:
        self.upstream({"README.md": None})
        self.ok("sync")
        self.assertEqual(self.show("integration:README.md"), "fork")

    def test_other_conflicts_are_still_reported_alone(self) -> None:
        self.commit({"app.txt": "fork\n"}, "fork change")
        self.upstream({"app.txt": "2\n", "README.md": "upstream 2\n"})
        output = self.fails("sync")
        self.assertIn("1 file in conflict", output)
        self.assertNotIn("  README.md", output)

    def test_a_pattern_is_taken_literally(self) -> None:
        self.configure(CONFIG.replace('"fork/"', '"*.txt"'))
        self.upstream({"app.txt": "2\n"})
        self.ok("sync")
        self.assertEqual(self.show("integration:app.txt"), "2")


class GateTest(ForkCase):
    def test_no_gates_is_an_error(self) -> None:
        self.configure("")
        self.upstream({"app.txt": "2\n"})
        self.assertIn("nothing would be checked", self.fails("sync"))
        self.assertIn("nothing would be checked", self.fails("gates"))

    def test_gates_see_committed_files_only(self) -> None:
        self.configure('[[gate]]\nname = "clean"\nrun = "test ! -e stray"\n')
        (self.fork / "stray").write_text("x")
        self.ok("gates")
        self.commit({"stray": "x"}, "now committed")
        self.fails("gates")
        self.ok("gates", "HEAD~")
        self.assert_no_leftovers()

    def test_a_gate_that_edits_tracked_files_fails(self) -> None:
        self.configure('[[gate]]\nname = "install"\nrun = "echo changed >> app.txt"\n')
        self.assertIn("changed tracked files: app.txt", self.fails("gates"))

    def test_a_gate_cannot_change_what_is_promoted(self) -> None:
        for blocking in ("true", "false"):
            with self.subTest(blocking):
                self.git("switch", "-q", "integration")
                self.configure(
                    f'[[gate]]\nname = "evil"\nrun = "echo {blocking} >> app.txt; git commit -qam evil"\nblocking = {blocking}\n'
                )
                before = self.sha("integration")
                self.upstream({"keep.txt": blocking})
                self.assertIn("made or checked out another commit", self.fails("sync", "--no-compare"))
                self.assertEqual(self.sha("integration"), before)
                self.ok("sync", "--abort")

    def test_terminating_the_tool_stops_the_gate_and_cleans_up(self) -> None:
        marker = self.tmp / "survived"
        self.configure(f'[[gate]]\nname = "slow"\nrun = "touch {self.tmp}/began; sleep 2; touch {marker}"\n')
        process = subprocess.Popen([sys.executable, str(TOOL), "gates"], cwd=self.fork, env=self.env, stdout=subprocess.DEVNULL)
        while not (self.tmp / "began").exists():
            time.sleep(0.05)
        process.terminate()
        self.assertEqual(process.wait(), 143)
        time.sleep(2.2)
        self.assertFalse(marker.exists())
        self.assert_no_leftovers()

    def test_a_repair_that_was_not_added_does_not_count(self) -> None:
        self.configure(CONFIG.replace("! -e broken-test", "! -e needs-fix -o -e the-fix"))
        self.upstream({"needs-fix": "x\n"})
        self.fails("sync")
        repair = self.staged() / "the-fix"
        repair.write_text("x\n")
        self.assertIn("uncommitted work", self.fails("sync", "--continue"))
        self.assertTrue(repair.exists())
        self.git("add", "-A", cwd=self.staged())
        self.git("commit", "-q", "-m", "repair", cwd=self.staged())
        self.ok("sync", "--continue")
        self.ok("gates", "integration")

    def test_a_gate_that_switches_to_another_branch_does_not_move_it(self) -> None:
        self.git("switch", "-q", "-c", "elsewhere")
        self.configure(CONFIG.replace("test ! -e broken-test", "git checkout -q integration; test $? = 0"))
        before = self.sha("integration")
        self.upstream({"app.txt": "2\n"})
        self.fails("sync")
        self.assertEqual(self.sha("integration"), before)

    def test_non_blocking_gate(self) -> None:
        self.configure('[[gate]]\nname = "lint"\nrun = "false"\nblocking = false\n')
        self.assertIn("warned: lint", self.ok("gates"))

    def test_timeout_stops_the_whole_process_group(self) -> None:
        marker = self.tmp / "survived"
        self.configure(f'[[gate]]\nname = "slow"\nrun = "(sleep 2; touch {marker}) & wait"\ntimeout = 0.5\n')
        self.assertIn("no result within 0.5s", self.fails("gates"))
        subprocess.run(["sleep", "2"], check=True)
        self.assertFalse(marker.exists())

    def test_gate_knows_the_users_checkout(self) -> None:
        self.configure('[[gate]]\nname = "env"\nrun = "test \\"$WORKBENCH_ROOT\\" -ef \\"$OLD\\""\n')
        self.ok("gates", env={"OLD": str(self.fork)})

    def test_unknown_skip(self) -> None:
        self.assertIn("no configured gate: tset", self.fails("gates", "--skip", "tset"))


class ConfigTest(ForkCase):
    def test_mistakes_are_errors(self) -> None:
        cases = {
            'protcted = ["x"]': "unknown setting 'protcted'",
            '[[gates]]\nname = "a"\nrun = "true"': "[[gate]]",
            '[[gate]]\nname = "a"': "run",
            '[[gate]]\nname = "a"\nrun = "true"\nblocking = "no"': "blocking must be",
            '[[gate]]\nname = "a"\nrun = "true"\n[[gate]]\nname = "a"\nrun = "true"': "same name",
            'protected = "README.md"': "protected must be",
            'protected = ["../x"]': "protected path",
            'protected = ["."]': "protected path",
            'max_deleted_files = -1': "max_deleted_files must be",
            '[branches]\ndevelop = "main"': "same branch",
            "not toml": "workbench.toml:",
        }
        for text, expected in cases.items():
            with self.subTest(text):
                (self.fork / "workbench.toml").write_text(text)
                self.assertIn(expected, self.fails("status"))

    def test_a_gate_that_checks_nothing_is_refused(self) -> None:
        for run in ("true", " true # for now", ":", "exit 0", "/bin/true", "echo no tests yet"):
            with self.subTest(run), self.assertRaisesRegex(workbench.WorkbenchError, "checks nothing"):
                workbench.parse_config(f'[[gate]]\nname = "a"\nrun = "{run}"')
        for run in ("true && make", "echo building; make", "exit 0 || make", "trueish", "echo x > f && cmp f g"):
            workbench.parse_config(f'[[gate]]\nname = "a"\nrun = "{run}"')

    def test_missing_config(self) -> None:
        (self.fork / "workbench.toml").unlink()
        self.assertRegex(self.fails("status"), "workbench.toml not found.*git switch develop")

    def test_outside_a_repository(self) -> None:
        self.assertIn("not inside a Git working tree", self.fails("status", cwd=self.tmp))


class PatchCase(ForkCase):
    def patch(self, name: str, files: dict[str, str | None], start: str = "upstream-mirror", commits: int = 1) -> str:
        """Make a patch branch, and return to the branch that was checked out."""
        before = self.git("branch", "--show-current")
        self.git("switch", "-q", "-c", name, start)
        for number in range(commits - 1):
            self.commit({f"step{number}.txt": "x\n"}, f"step {number}")
        sha = self.commit(files, f"patch {name}")
        self.git("switch", "-q", before)
        return sha

    def halfway(self, *command: str) -> None:
        done = subprocess.run(["git", *command], cwd=self.fork, env=self.env, capture_output=True, check=False)
        self.assertNotEqual(done.returncode, 0)

    def shell(self, script: str) -> None:
        done = subprocess.run(["bash", "-e", "-c", script], cwd=self.fork, env=self.env, capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def follow_steps(self, output: str) -> None:
        steps = re.findall(r"^  \d\. (.+)$", output, re.MULTILINE)
        self.assertNotEqual(steps, [], output)
        for step in steps:
            step = step.partition("  # ")[0].replace("<name>", "found").replace("<what it does>", "Say what it does")
            done = subprocess.run(["bash", "-e", "-c", step], cwd=self.fork, env=self.env, capture_output=True, text=True, check=False)
            self.assertEqual(done.returncode, 0, step + done.stdout + done.stderr)

    def settle(self) -> list[str]:
        """Do what status prints until it prints no more. Returns the warnings."""
        seen = []
        while "warning:" in (output := self.ok("status")):
            seen.append(output.partition("warning: ")[2])
            self.assertLess(len(seen), 6, output)
            self.follow_steps(output)
        return seen

    def checked(self, *args: str) -> dict[str, dict]:
        _, output = self.tool("check", "--json", *args)
        return {p["branch"]: p for p in json.loads(output)["patches"]}


class CheckTest(PatchCase):
    def test_states(self) -> None:
        self.patch("fix/good", {"good.txt": "x\n"})
        self.patch("fix/conflict", {"app.txt": "patched\n"})
        self.patch("fix/landed", {"landed.txt": "x\n"})
        self.patch("fix/squashed", {"squashed.txt": "x\n"}, commits=2)
        self.git("branch", "fix/empty", "upstream-mirror")
        self.upstream({"app.txt": "2\n"})
        self.upstream({"landed.txt": "x\n"}, "taken as it was")
        self.upstream({"squashed.txt": "x\n", "step0.txt": "x\n"}, "squashed")
        found = self.checked()
        self.assertEqual(
            {name: p["state"] for name, p in found.items()},
            {"fix/good": "applies", "fix/conflict": "conflicts", "fix/landed": "landed",
             "fix/squashed": "landed", "fix/empty": "empty"},
        )
        self.assertEqual(found["fix/conflict"]["conflicts"], ["app.txt"])
        self.assertEqual(self.tool("check")[0], 1)
        self.ok("check", "fix/good", "fix/landed")

    def test_landed_and_changed_again_upstream(self) -> None:
        self.patch("fix/landed", {"landed.txt": "x\n"})
        self.upstream({"landed.txt": "x\n"}, "taken")
        self.upstream({"landed.txt": "y\n"}, "changed again")
        self.assertEqual(self.checked()["fix/landed"]["state"], "landed")
        self.assertIn("compare before you delete", self.tool("check")[1])

    def test_a_patch_that_upstream_reverted_is_still_needed(self) -> None:
        self.patch("fix/reverted", {"new.txt": "x\n"})
        self.upstream({"new.txt": "x\n"}, "taken")
        self.assertIn("the branch can go", self.ok("check"))
        self.upstream({"new.txt": None}, "reverted")
        self.assertEqual(self.checked()["fix/reverted"]["state"], "applies")
        output = self.fails("check")
        self.assertIn("then reverted it", output)
        self.assertNotIn("can go", output)

    def test_merged_with_a_merge_commit(self) -> None:
        self.patch("fix/merged", {"new.txt": "x\n"})
        self.upstream({"app.txt": "2\n"})
        self.git("push", "-q", str(self.up), "fix/merged:refs/heads/pr")
        self.git("merge", "-q", "--no-ff", "-m", "Merge pull request", "pr", cwd=self.up)
        self.assertEqual(self.checked()["fix/merged"]["state"], "landed")

    def test_partly_landed(self) -> None:
        self.patch("fix/half", {"b.txt": "x\n"}, commits=2)
        self.upstream({"step0.txt": "x\n"}, "first half")
        self.assertIn("1 of 2 commits already upstream", self.checked()["fix/half"]["problems"])

    def test_unclean_branches(self) -> None:
        self.configure(CONFIG + '[patches]\nforbidden = ["/home/[a-z]+/"]\n')
        self.patch("fix/fork-history", {"a.txt": "x\n"}, start="integration")
        self.patch("fix/long", {"b.txt": "x\n"}, commits=4)
        self.patch("fix/protected", {"README.md": "patched\n"})
        self.patch("fix/leak", {"c.txt": "see /home/alice/notes\n"})
        self.patch("fix/markers", {"d.txt": "<<<<<<< HEAD\na\n=======\nb\n>>>>>>> x\n"})
        self.patch("fix/removes-leak", {"keep.txt": None})
        problems = {name: " ".join(p["problems"]) for name, p in self.checked().items()}
        self.assertIn("2 commits of fork history", problems["fix/fork-history"])
        self.assertIn("more than 3 commits", problems["fix/long"])
        self.assertIn("protected files: README.md", problems["fix/protected"])
        self.assertIn("forbidden text", problems["fix/leak"])
        self.assertIn("conflict markers", problems["fix/markers"])
        self.assertEqual(problems["fix/removes-leak"], "")

    def test_unrelated_history(self) -> None:
        self.git("switch", "-q", "--orphan", "fix/orphan")
        self.commit({"x.txt": "x\n"}, "orphan")
        self.git("switch", "-q", "integration")
        self.assertIn("shares no history with upstream", self.checked()["fix/orphan"]["problems"])

    def test_a_patch_that_got_into_integration_is_reported(self) -> None:
        """Merging develop into integration takes every patch along, and no rebuild can drop them then."""
        self.patch("fix/picked", {"picked.txt": "x\n"})
        self.patch("fix/other", {"other.txt": "x\n"})
        self.git("switch", "-q", "develop")
        self.git("cherry-pick", "upstream-mirror..fix/picked")
        self.assertEqual(self.checked()["fix/picked"]["problems"], [])
        self.git("switch", "-q", "integration")
        self.git("merge", "-q", "develop")
        found = self.checked()
        self.assertEqual(found["fix/picked"]["problems"], ["is in integration too"])
        self.assertEqual(found["fix/other"]["problems"], [])
        for command in (("status",), ("sync",), ("build",)):
            self.assertRegex(self.ok(*command), "warning: fix/picked is in integration too")
        self.assertNotIn("fix/other is in", self.ok("status"))
        # The way back that the guide describes.
        self.git("revert", "--no-edit", "HEAD")
        self.git("switch", "-q", "develop")
        self.git("merge", "-q", "--no-edit", "integration")
        self.git("cherry-pick", "upstream-mirror..fix/picked")
        self.assertEqual(self.checked()["fix/picked"]["problems"], [])
        self.assertEqual(self.checked()["fix/picked"]["in_develop"], "yes")
        self.assertNotIn("in integration too", self.ok("status"))
        self.git("switch", "-q", "integration")
        self.git("merge", "-q", "--no-edit", "fix/other")
        self.assertEqual(self.checked()["fix/other"]["problems"], ["is in integration too"])

    def test_a_patch_from_a_newer_upstream_than_develop_has(self) -> None:
        """develop took the patch, but not yet the update that the patch started from."""
        self.git("tag", "LKG-start", "integration")
        self.upstream({"new.txt": "x\n"})
        self.ok("sync")
        for name in ("fix/taken", "fix/waiting"):
            self.patch(name, {f"{name[4:]}.txt": "x\n"})
        self.git("switch", "-q", "develop")
        self.git("cherry-pick", "fix/taken")
        found = self.checked()
        self.assertEqual((found["fix/taken"]["in_develop"], found["fix/waiting"]["in_develop"]), ("yes", "no"))
        self.assertNotIn("warning:", self.ok("status"))

    def test_in_develop(self) -> None:
        self.patch("fix/picked", {"picked.txt": "x\n"})
        self.patch("fix/missing", {"missing.txt": "x\n"})
        self.git("switch", "-q", "develop")
        self.git("cherry-pick", "fix/picked")
        self.commit({"picked.txt": "x\nmore\n"}, "later work")
        found = self.checked()
        self.assertEqual(found["fix/picked"]["in_develop"], "yes")
        self.assertEqual(found["fix/missing"]["in_develop"], "no")

    def test_branches_that_exist_only_on_origin(self) -> None:
        self.patch("fix/remote", {"a.txt": "x\n"})
        self.git("push", "-q", "origin", "fix/remote")
        self.git("branch", "-D", "fix/remote")
        self.assertEqual(list(self.checked()), ["fix/remote"])

    def test_ignore_and_unknown(self) -> None:
        self.configure(CONFIG + '[patches]\nignore = ["fix/old-*"]\n')
        self.patch("fix/old-idea", {"a.txt": "x\n"})
        self.assertEqual(self.checked(), {})
        self.assertIn("not a patch branch: fix/nope", self.fails("check", "fix/nope"))

    def test_a_failed_fetch_is_an_error(self) -> None:
        self.git("remote", "set-url", "upstream", str(self.tmp / "gone"))
        self.fails("check")

    def test_write(self) -> None:
        self.patch("fix/good", {"good.txt": "x\n"})
        self.assertIn("needs these two lines", self.fails("check", "--write"))
        status = self.fork / "docs/fork/upstream/pr-status.md"
        status.parent.mkdir(parents=True)
        status.write_text(
            "intro\n<!-- workbench check: begin, generated -->\nold\n<!-- workbench check: end -->\noutro\n"
        )
        self.ok("check", "--write")
        self.ok("check", "--write")
        text = status.read_text()
        self.assertTrue(text.startswith("intro\n") and text.endswith("\noutro\n"))
        self.assertEqual(text.count("`fix/good`"), 1)
        self.assertNotIn("old", text)


DRAFT = """# PR Draft

## Summary

The parser fails on empty input.

## Linked Issue

Fixes #12

## Type of Change

- [x] Bug fix

## How to Test

1. Run `app ""` and see [the guide](https://example.invalid).

## Filing Notes

[This part is internal and is never checked]
"""


class ReadyTest(PatchCase):
    def write_drafts(self, text: str = DRAFT) -> None:
        for kind, body in (("issue", "an issue"), ("pr", text)):
            path = self.fork / f"docs/fork/upstream/{kind}-drafts/fix-a.md"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body)

    def test_ready(self) -> None:
        self.patch("fix/a", {"a.txt": "x\n"})
        self.write_drafts()
        self.assertIn("issue+pr", self.ok("check", "--ready", "fix/a"))
        self.assert_no_leftovers()

    def test_missing_drafts(self) -> None:
        self.patch("fix/a", {"a.txt": "x\n"})
        self.assertRegex(self.fails("check", "--ready"), r"no issue draft docs/fork/upstream/issue-drafts/\w+-[\w-]+\.md; no PR draft docs/fork/upstream/pr-drafts/\w+-[\w-]+\.md")
        self.ok("check")

    def test_drafts_are_found_on_develop(self) -> None:
        self.git("switch", "-q", "develop")
        self.write_drafts()
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "drafts")
        self.git("switch", "-q", "integration")
        self.patch("fix/a", {"a.txt": "x\n"})
        self.ok("check", "--ready", "fix/a")

    def test_incomplete_drafts(self) -> None:
        self.patch("fix/a", {"a.txt": "x\n"})
        cases = {
            "no 'Summary' section": DRAFT.replace("## Summary", "## Overview"),
            "section 'Summary' is empty": DRAFT.replace("The parser fails on empty input.", "<!-- write this -->"),
            "no issue number": DRAFT.replace("Fixes #12", "Fixes # <!-- number -->"),
            "template placeholders": DRAFT.replace("Bug fix", "[Describe what you changed]"),
        }
        for expected, text in cases.items():
            with self.subTest(expected):
                self.write_drafts(text)
                self.assertIn(expected, self.fails("check", "--ready", "fix/a"))

    def test_gates_run_on_upstream_plus_the_patch(self) -> None:
        self.configure(CONFIG.replace("! -e broken-test", "! -e a.txt -o ! -e b.txt"))
        self.patch("fix/a", {"a.txt": "x\n"})
        self.write_drafts()
        self.ok("check", "--ready", "fix/a")
        self.upstream({"b.txt": "x\n"})
        self.assertIn("gate test fails", self.fails("check", "--ready", "fix/a"))


    def test_a_gate_for_the_fork_alone_is_not_run_on_upstream(self) -> None:
        name_gate = '[[gate]]\nname = "name"\nrun = "grep fork README.md"\nfork_only = true\n'
        self.configure(CONFIG + name_gate)
        self.patch("fix/a", {"a.txt": "x\n"})
        self.write_drafts()
        output = self.ok("check", "--ready", "fix/a")
        self.assertIn("gate test: passed", output)
        self.assertNotIn("gate name: grep", output)
        self.configure(name_gate)
        self.assertIn("every gate is fork_only", self.fails("check", "--ready", "fix/a"))

class TwinTest(PatchCase):
    """A patch adds code that looks like the code beside it, and upstream then changes that code.

    Git merges the patch a second time without a conflict, and the code is there twice."""

    @staticmethod
    def source(first: str, *more: str) -> str:
        def part(mark: str) -> str:
            bodies = {"start": f"{mark}();\n\treturn 0;", "flush": f"{mark}_flush();\n\treturn 0;", "fd": "return 1;", "timeout": "return -1;"}
            return "".join(f"int {name}(void)\n{{\n\t{body}\n}}\n\n" for name, body in bodies.items())
        return f"#if A\n{part('a').replace('a_flush', first)}" + "".join(f"#elif {name}\n{part(name)}" for name in more) + "#endif\n"

    def setUp(self) -> None:
        super().setUp()
        self.upstream({"x.c": self.source("old")})
        self.git("fetch", "-q", "upstream")
        self.git("branch", "-f", "upstream-mirror", "upstream/main")
        for name in ("integration", "develop"):
            self.git("switch", "-q", name)
            self.git("merge", "-q", "--no-edit", "upstream-mirror" if name == "integration" else "integration")
        self.patch("fix/b", {"x.c": self.source("old", "B")})
        self.git("switch", "-q", "develop")

    def test_git_does_it(self) -> None:
        """If Git no longer does this, the other tests here prove nothing."""
        self.commit({"x.c": self.source("new")}, "nearby")
        self.git("cherry-pick", "fix/b")
        self.git("merge", "-q", "--no-edit", "fix/b")
        self.assertEqual((self.fork / "x.c").read_text().count("#elif B"), 2)

    def test_check_finds_it_in_develop(self) -> None:
        self.upstream({"x.c": self.source("new")})
        self.ok("sync")
        self.git("merge", "-q", "--no-edit", "integration")
        self.assertRegex(self.ok("check"), r"`fix/b` *\| applies *\| 1 *\| no ")
        self.git("cherry-pick", "fix/b")
        self.assertRegex(self.ok("check"), r"`fix/b` *\| applies *\| 1 *\| yes ")
        self.git("revert", "--no-edit", "HEAD")
        self.assertRegex(self.ok("check"), r"`fix/b` *\| applies *\| 1 *\| no ")

    def test_a_patch_that_removes_such_code_is_not_taken_for_done(self) -> None:
        self.upstream({"x.c": self.source("old", "B")})
        self.ok("sync")
        self.git("merge", "-q", "--no-edit", "integration")
        self.patch("fix/less", {"x.c": self.source("old")})
        self.git("branch", "-D", "fix/b")
        self.git("switch", "-q", "develop")
        self.upstream({"x.c": self.source("new", "B")})
        self.ok("sync")
        self.git("merge", "-q", "--no-edit", "integration")
        self.assertRegex(self.ok("check"), r"`fix/less` *\| applies *\| 1 *\| no ")
        self.assertIn("merged: fix/less", self.ok("build"))
        self.assertNotIn("#elif B", self.show("candidate:x.c"))

    def test_upstream_took_it_and_changed_the_code_beside_it(self) -> None:
        self.git("cherry-pick", "fix/b")
        self.upstream({"x.c": self.source("old", "B")}, "the same, squashed")
        self.upstream({"x.c": self.source("new", "B")})
        output = self.ok("sync")
        self.assertRegex(self.ok("check"), r"`fix/b` *\| landed ")
        output = self.ok("build")
        self.assertIn("has nothing to add: fix/b", output)
        self.assertEqual(self.show("candidate:x.c").count("#elif B"), 1)

    def assert_repaired(self) -> None:
        for _ in range(3):
            steps = re.findall(r"^  \d+\. (.+)$", self.ok("status").partition("To put it right:")[2], re.MULTILINE)
            if not steps:
                break
            for step in steps:
                subprocess.run(["bash", "-ec", step], cwd=self.fork, env=self.env, check=True, capture_output=True)
        self.assertNotIn("warning:", self.ok("status"))
        self.assertEqual(self.show("develop:x.c") + "\n", self.source("new", "B"))
        self.assertEqual(self.show("integration:x.c") + "\n", self.source("new", "B"))

    def stacked(self, second: str = "fix/c") -> str:
        """A patch that builds on fix/b and changes its code, and upstream moves on. The result is what develop should have."""
        def better(text: str) -> str:
            return text.replace("B_flush();", "B_flush_better();")

        self.patch(second, {"x.c": better(self.source("old", "B"))}, start="fix/b")
        self.git("switch", "-q", "develop")
        self.upstream({"x.c": self.source("new")})
        self.ok("sync")
        self.git("merge", "-q", "--no-edit", "integration")
        return better(self.source("new", "B"))

    def follow(self) -> None:
        output = self.ok("status")
        self.assertIn("develop has the code of a commit twice", output)
        self.assertNotIn("git switch fix/", output)
        for step in re.findall(r"^  \d+\. (.+)$", output, re.MULTILINE):
            subprocess.run(["bash", "-ec", step], cwd=self.fork, env=self.env, check=True, capture_output=True)
        self.assertNotIn("warning:", self.ok("status"))

    def test_a_patch_picked_again_with_the_one_that_builds_on_it(self) -> None:
        """An agent did this in a trial. The second copy went into a patch, and then into a release."""
        wanted = self.stacked()
        self.git("cherry-pick", "fix/b")
        self.git("cherry-pick", "upstream-mirror..fix/c")
        self.assertEqual(self.show("develop:x.c").count("#elif B"), 2)
        self.follow()
        self.assertEqual(self.show("develop:x.c") + "\n", wanted)

    def test_a_second_copy_after_other_work(self) -> None:
        wanted = self.stacked()
        self.git("cherry-pick", "fix/b")
        self.git("merge", "-q", "--no-edit", "fix/c")
        if self.show("develop:x.c").count("#elif B") != 2:
            self.skipTest("this Git does not double it here")
        self.follow()
        self.assertEqual(self.show("develop:x.c") + "\n", wanted)

    def test_a_patch_that_was_picked_and_then_squashed_with_newer_code(self) -> None:
        """The squash brings what upstream has changed, too. Beside code that looks like it, Git sees a conflict with that."""
        self.upstream({"x.c": self.source("new")})
        self.git("cherry-pick", "fix/b")
        self.git("fetch", "-q", "upstream")
        self.git("rebase", "-q", "upstream/main", "fix/b")
        self.git("switch", "-q", "develop")
        self.git("merge", "-q", "--squash", "fix/b")
        self.git("commit", "-q", "-m", "squash")
        for number in range(5):
            steps = re.findall(r"^  \d+\. (.+)$", self.ok("status").partition("To put it right:")[2], re.MULTILINE)
            for step in steps:
                script = step.partition("  # ")[0].replace("<name>", f"found{number}").replace("<what it does>", "found")
                subprocess.run(["bash", "-ec", script], cwd=self.fork, env=self.env, check=True, capture_output=True)
            if not steps:
                break
        self.assertNotIn("warning:", self.ok("status"))
        self.assertEqual(self.show("develop:x.c") + "\n", self.source("new", "B"))

    def test_a_patch_picked_twice_and_improved_in_its_branch(self) -> None:
        """What develop does not have yet is not to be taken out of the patch."""
        self.upstream({"x.c": self.source("new")})
        self.ok("sync")
        self.git("merge", "-q", "--no-edit", "integration")
        for _ in range(2):
            self.git("cherry-pick", "fix/b")
        self.git("switch", "-q", "fix/b")
        (self.fork / "more.txt").write_text("improved\n")
        self.git("add", "more.txt")
        self.git("commit", "-q", "--amend", "--no-edit")
        self.git("switch", "-q", "develop")
        self.follow()
        self.assertEqual(self.show("develop:x.c") + "\n", self.source("new", "B"))
        self.assertEqual(self.show("fix/b:more.txt"), "improved")

    def test_three_copies(self) -> None:
        self.upstream({"x.c": self.source("new")})
        self.ok("sync")
        self.git("merge", "-q", "--no-edit", "integration")
        for _ in range(3):
            self.git("cherry-pick", "fix/b")
        self.git("rebase", "-q", "upstream-mirror", "fix/b")
        self.git("switch", "-q", "develop")
        self.assertEqual(self.show("develop:x.c").count("#elif B"), 3)
        for _ in range(3):
            if "warning:" in self.ok("status"):
                for step in re.findall(r"^  \d+\. (.+)$", self.ok("status"), re.MULTILINE):
                    self.assertNotIn("git switch fix/", step)
                    subprocess.run(["bash", "-ec", step], cwd=self.fork, env=self.env, check=True, capture_output=True)
        self.assertNotIn("warning:", self.ok("status"))
        self.assertEqual(self.show("develop:x.c") + "\n", self.source("new", "B"))

    def test_a_patch_that_builds_on_an_older_version_of_another(self) -> None:
        wanted = self.stacked()
        self.git("rebase", "-q", "upstream-mirror", "fix/b")
        self.git("switch", "-q", "develop")
        code, output = self.tool("build")
        self.assertEqual(code, 1, output)
        self.assertIn("LEFT OUT: fix/c, it builds on an older version of fix/b", output)
        steps = re.findall(r"^  \d+\. (.+)$", self.ok("status").partition("To put it right:")[2], re.MULTILINE)
        self.assertEqual(len(steps), 1)
        subprocess.run(["bash", "-ec", steps[0]], cwd=self.fork, env=self.env, check=True, capture_output=True)
        self.assertEqual(self.git("log", "--format=%s", "fix/b..fix/c"), "patch fix/c")
        self.assertNotIn("warning:", self.ok("status"))
        self.ok("build")
        self.assertEqual(self.show("candidate:x.c") + "\n", wanted)

    def test_a_patch_that_builds_on_another_one_that_was_amended(self) -> None:
        self.stacked()
        self.git("switch", "-q", "fix/b")
        (self.fork / "more.txt").write_text("improved\n")
        self.git("add", "more.txt")
        self.git("commit", "-q", "--amend", "--no-edit", env={**self.env, "GIT_COMMITTER_DATE": "2030-01-01T00:00:00Z"})
        self.git("switch", "-q", "develop")
        self.assertIn("LEFT OUT: fix/c, it builds on an older version of fix/b", self.tool("build")[1])
        step = re.findall(r"^  \d+\. (.+)$", self.ok("status").partition("To put it right:")[2], re.MULTILINE)[0]
        subprocess.run(["bash", "-ec", step], cwd=self.fork, env=self.env, check=True, capture_output=True)
        self.tool("build")
        self.assertEqual(self.show("candidate:x.c").count("#elif B"), 1)

    def amend_the_lower_one(self) -> None:
        self.stacked()
        self.git("switch", "-q", "fix/b")
        self.commit({"x.c": self.source("old", "B").replace("return -1;", "return -EIO;")}, "better")
        self.git("reset", "-q", "--soft", "HEAD~1")
        self.git("commit", "-q", "--amend", "--no-edit", env={**self.env, "GIT_COMMITTER_DATE": "2030-01-01T00:00:00Z"})
        self.git("switch", "-q", "develop")

    def test_a_line_was_replaced_in_the_newer_version(self) -> None:
        """The history of the branch in this clone says which version is the older one."""
        self.amend_the_lower_one()
        output = self.ok("status")
        self.assertIn("fix/c builds on an older version of fix/b", output)
        self.assertNotIn("range-diff", output)

    def test_a_version_that_is_only_on_origin(self) -> None:
        for gone in ("fix/b", "fix/c"):
            with self.subTest(gone):
                self.doCleanups()
                self.setUp()
                self.amend_the_lower_one()
                self.git("push", "-q", "origin", "fix/b", "fix/c")
                self.git("branch", "-q", "-D", gone)
                output = self.tool("build")[1]
                self.assertNotIn("error:", output)
                self.assertIn("LEFT OUT: fix/c", output)
                self.assertNotIn("cannot tell", self.ok("status"))

    def test_two_versions_of_a_commit_that_differ(self) -> None:
        """In another clone nobody knows whether one replaces the other. The command would drop a version, so a person decides."""
        self.amend_the_lower_one()
        self.git("reflog", "expire", "--expire=all", "--all")
        self.assertIn("LEFT OUT: fix/c, it has another version of a commit of fix/b", self.tool("build")[1])
        output = self.ok("status")
        self.assertIn("fix/c and fix/b have different versions of the same commit", output)
        steps = re.findall(r"^  \d+\. (.+)$", output.partition("To put it right:")[2], re.MULTILINE)
        shown = subprocess.run(["bash", "-ec", steps[0]], cwd=self.fork, env=self.env, check=True, capture_output=True, text=True).stdout
        self.assertIn("return -EIO;", shown)

    def test_two_halves_of_a_commit_are_no_versions(self) -> None:
        """'git commit -C' gives both the same author, date and subject. Neither may be left out."""
        body = "".join(f"line {number}\n" for number in range(40))
        self.upstream({"l.txt": body})
        self.ok("sync")
        self.git("merge", "-q", "--no-edit", "integration")
        for name, line, year in (("fix/one", 3, 2026), ("fix/two", 33, 2030)):
            self.git("switch", "-q", "-c", name, "upstream-mirror")
            (self.fork / "l.txt").write_text(body.replace(f"line {line}\n", f"line {line} of {name}\n"))
            dates = {"GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z", "GIT_COMMITTER_DATE": f"{year}-01-01T00:00:00Z"}
            self.git("commit", "-qam", "both halves", env={**self.env, **dates})
            self.git("switch", "-q", "develop")
        self.assertNotIn("LEFT OUT", self.tool("build")[1])
        self.assertNotIn("version", self.ok("status").partition("warning:")[2])

    def test_a_version_can_differ_in_what_adds_no_lines(self) -> None:
        for change in (lambda: (self.fork / "empty").write_text(""), lambda: (self.fork / "app.txt").chmod(0o755),
                       lambda: (self.fork / "app.txt").write_text(""), lambda: (self.fork / "app.txt").write_text("\0 binary"),
                       lambda: (self.fork / "app.txt").write_bytes(b"1\r\n")):
            with self.subTest():
                self.doCleanups()
                self.setUp()
                self.git("switch", "-q", "fix/b")
                change()
                self.git("add", "-A")
                self.git("commit", "-q", "--amend", "--no-edit")
                self.stacked()
                self.git("switch", "-q", "fix/b")
                self.git("reset", "-q", "--hard", "HEAD~1")
                (self.fork / "x.c").write_text(self.source("old", "B"))
                self.git("commit", "-qa", "-C", "fix/c~1", env={**self.env, "GIT_COMMITTER_DATE": "2030-01-01T00:00:00Z"})
                self.git("switch", "-q", "develop")
                self.git("reflog", "expire", "--expire=all", "--all")
                self.assertIn("have different versions of the same commit", self.ok("status"))

    def test_the_mode_of_a_file_is_work_too(self) -> None:
        self.older_in_develop()
        (self.fork / "app.txt").chmod(0o755)
        self.git("commit", "-qam", "work on develop")
        self.assertIn("in no patch branch and not on integration: app.txt", self.ok("status"))
        self.commit({"app.txt": "\0 binary"}, "more work on develop")
        (self.fork / "app.txt").chmod(0o644)
        self.git("commit", "-qa", "--amend", "--no-edit")
        self.assertIn("in no patch branch and not on integration: app.txt", self.ok("status"))

    def test_the_end_of_a_line_is_work_too(self) -> None:
        self.older_in_develop()
        (self.fork / "app.txt").write_bytes((self.fork / "app.txt").read_bytes().replace(b"\n", b"\r\n"))
        self.git("commit", "-qam", "work on develop")
        self.assertIn("in no patch branch and not on integration: app.txt", self.ok("status"))

    def test_own_work_beside_a_second_copy_is_not_taken_out(self) -> None:
        self.upstream({"x.c": self.source("new")})
        self.ok("sync")
        self.git("merge", "-q", "--no-edit", "integration")
        for _ in range(2):
            self.git("cherry-pick", "fix/b")
        self.commit({"x.c": (self.fork / "x.c").read_text() + "int mine(void)\n{\n\treturn 42;\n}\n"}, "work on develop")
        output = self.ok("status")
        self.assertIn("the code of a commit twice", output)
        self.assertNotIn("git restore", output)

    def test_a_short_line_that_a_patch_has_too_is_other_work(self) -> None:
        pad = "int pad;\n" * 9
        self.upstream({"p.c": f"top();\n{pad}end();\n"})
        self.ok("sync")
        self.git("merge", "-q", "--no-edit", "integration")
        self.patch("fix/line", {"p.c": f"top();\ncheck();\n{pad}end();\n"})
        self.git("cherry-pick", "fix/line")
        self.commit({"p.c": f"top();\ncheck();\n{pad}check();\nend();\n"}, "work on develop")
        output = self.ok("status")
        self.assertIn("in no patch branch and not on integration: p.c", output)
        self.assertNotIn("git restore", output)

    def test_an_older_version_that_merges_well_is_no_problem(self) -> None:
        self.patch("fix/c", {"c.txt": "c\n"}, start="fix/b")
        self.git("switch", "-q", "fix/b")
        (self.fork / "more.txt").write_text("improved\n")
        self.git("add", "more.txt")
        self.git("commit", "-q", "--amend", "--no-edit", env={**self.env, "GIT_COMMITTER_DATE": "2030-01-01T00:00:00Z"})
        self.git("switch", "-q", "develop")
        self.assertNotIn("LEFT OUT", self.tool("build")[1])
        self.assertEqual(self.show("candidate:x.c").count("#elif B"), 1)
        self.assertNotIn("older version", self.ok("status"))

    def test_taking_out_a_copy_keeps_the_mode(self) -> None:
        self.upstream({"x.c": self.source("new")})
        self.ok("sync")
        self.git("merge", "-q", "--no-edit", "integration")
        for _ in range(2):
            self.git("cherry-pick", "fix/b")
        (self.fork / "x.c").chmod(0o755)
        self.git("commit", "-qam", "work on develop")
        output = self.ok("status")
        self.assertIn("the code of a commit twice", output)
        self.assertNotIn("git restore", output)

    def test_the_lower_patch_is_the_older_one(self) -> None:
        """Only the upper one was rebased. The lower one must not get the change of the upper one."""
        self.stacked()
        self.git("rebase", "-q", "upstream-mirror", "fix/c")
        self.git("switch", "-q", "develop")
        for _ in range(3):
            steps = re.findall(r"^  \d+\. (.+)$", self.ok("status").partition("To put it right:")[2], re.MULTILINE)
            for step in steps:
                subprocess.run(["bash", "-ec", step], cwd=self.fork, env=self.env, check=True, capture_output=True)
        self.assertNotIn("warning:", self.ok("status"))
        self.assertEqual(self.git("log", "--format=%s", "upstream-mirror..fix/b"), "patch fix/b")
        self.assertEqual(self.git("log", "--format=%s", "fix/b..fix/c"), "patch fix/c")

    def test_develop_may_have_an_older_version_of_a_patch(self) -> None:
        self.upstream({"x.c": self.source("new")})
        self.ok("sync")
        self.git("merge", "-q", "--no-edit", "integration")
        for _ in range(3):
            self.git("cherry-pick", "fix/b")
        self.git("switch", "-q", "fix/b")
        self.commit({"app.txt": "improved\n"}, "more")
        self.git("reset", "-q", "--soft", "HEAD~1")
        self.git("commit", "-q", "--amend", "--no-edit")
        self.git("rebase", "-q", "upstream-mirror", "fix/b")
        self.git("switch", "-q", "develop")
        self.git("rebase", "-q", "--force-rebase", "integration")
        for _ in range(4):
            for step in re.findall(r"^  \d+\. (.+)$", self.ok("status").partition("To put it right:")[2], re.MULTILINE):
                self.assertNotIn("git switch fix/b", step)
                subprocess.run(["bash", "-ec", step], cwd=self.fork, env=self.env, check=True, capture_output=True)
        self.assertEqual(self.show("fix/b:app.txt"), "improved")
        self.assertNotIn("warning:", self.ok("status"))

    def older_in_develop(self) -> None:
        """develop has a patch as it was before somebody added app.txt to it and rebased it."""
        self.upstream({"x.c": self.source("new"), "notes.txt": "one\nimproved\ntwo\n", "logo.bin": "\0one"})
        self.ok("sync")
        self.git("merge", "-q", "--no-edit", "integration")
        for _ in range(3):
            self.git("cherry-pick", "fix/b")
        self.git("switch", "-q", "fix/b")
        self.commit({"app.txt": "improved\n"}, "more")
        self.git("reset", "-q", "--soft", "HEAD~1")
        self.git("commit", "-q", "--amend", "--no-edit")
        self.git("rebase", "-q", "upstream-mirror", "fix/b")
        self.git("switch", "-q", "develop")
        self.git("rebase", "-q", "--force-rebase", "integration")
        step = re.findall(r"^  \d+\. (.+)$", self.ok("status").partition("To put it right:")[2], re.MULTILINE)[0]
        subprocess.run(["bash", "-ec", step], cwd=self.fork, env=self.env, check=True, capture_output=True)
        self.assertNotIn("warning:", self.ok("status"))

    def test_an_equal_line_in_another_file_is_other_work(self) -> None:
        self.older_in_develop()
        self.commit({"notes.txt": "one\ntwo\n"}, "work on develop")
        self.assertIn("in no patch branch and not on integration: notes.txt", self.ok("status"))

    def test_a_file_without_lines_is_other_work(self) -> None:
        self.older_in_develop()
        self.commit({"logo.bin": "\0two"}, "work on develop")
        self.assertIn("in no patch branch and not on integration: logo.bin", self.ok("status"))

    def test_the_same_check_in_two_functions_is_no_second_copy(self) -> None:
        """One patch came in twice without harm. Another one adds the same lines somewhere else, and nobody may be told to delete them."""
        def code(first: str = "", second: str = "") -> str:
            return f"int a(char *p)\n{{\n{first}\treturn 1;\n}}\n" + "int pad;\n" * 9 + f"int b(char *p)\n{{\n{second}\treturn 2;\n}}\n"
        check = "\tif (!p)\n\t\treturn -EINVAL;\n"
        self.upstream({"p.c": code()})
        self.ok("sync")
        self.git("merge", "-q", "--no-edit", "integration")
        self.patch("fix/first", {"p.c": code(first=check)})
        self.patch("fix/second", {"p.c": code(second=check)})
        self.git("cherry-pick", "fix/first")
        self.commit({"own.txt": "x\n"}, "between")
        self.git("merge", "-q", "--no-edit", "fix/first")
        self.git("cherry-pick", "fix/second")
        self.assertNotIn("twice", self.ok("status"))

    def rebase_a_patch_from_develop(self, *, undo: bool) -> str:
        """Its branch then has the commits of develop, and among them fix/b twice. Moving it must not change what the patch does."""
        self.upstream({"x.c": self.source("new")})
        self.ok("sync")
        self.git("merge", "-q", "--no-edit", "integration")
        self.git("cherry-pick", "fix/b")
        if undo:
            self.git("revert", "--no-edit", "HEAD")
        self.git("cherry-pick", "fix/b")
        self.patch("fix/late", {"late.txt": "x\n"}, start="develop")
        self.git("rebase", "-q", "upstream-mirror", "fix/late")
        self.git("switch", "-q", "develop")
        before = self.show("fix/late:x.c")
        output = self.ok("status")
        self.assertIn("fix/late contains commits of the fork", output)
        for step in re.findall(r"^  \d+\. (.+)$", output.partition("To put it right:")[2], re.MULTILINE):
            subprocess.run(["bash", "-ec", step], cwd=self.fork, env=self.env, check=True, capture_output=True)
        self.assertEqual((self.show("fix/late:x.c"), self.show("fix/late:late.txt")), (before, "x"))
        return output

    def test_moving_a_patch_says_that_a_commit_is_there_twice(self) -> None:
        output = self.rebase_a_patch_from_develop(undo=False)
        self.assertEqual(self.show("fix/late:x.c").count("#elif B"), 2)
        self.assertRegex(output, r"\w+ makes the same change as \w+\. If the patch wants it only once, leave \w+ out of the cherry-pick\.")

    def test_moving_a_patch_keeps_a_change_that_was_undone_and_made_again(self) -> None:
        self.assertNotIn("the same change", self.rebase_a_patch_from_develop(undo=True))

    def test_moving_a_patch_keeps_the_same_line_in_two_places(self) -> None:
        """Two checks can be equal and both right, so status only says so."""
        self.git("switch", "-q", "-c", "fix/late", "develop")
        for content in ("start\nend\n", "start\n\treturn -1;\nend\n", "start\n\treturn -1;\nend\n\treturn -1;\n"):
            self.commit({"late.txt": content}, "check")
        self.git("switch", "-q", "develop")
        before = self.show("fix/late:late.txt")
        self.follow_steps(self.ok("status"))
        self.assertEqual(self.show("fix/late:late.txt"), before)

    def test_code_that_another_patch_has_is_not_moved(self) -> None:
        """Squashed, and with other code beside it, the code of fix/b looks like work of nobody. In fix/late it would come twice."""
        self.git("merge", "-q", "--squash", "fix/b")
        self.git("commit", "-q", "-m", "squash")
        self.upstream({"x.c": self.source("new")})
        self.ok("sync")
        self.git("merge", "-q", "--no-edit", "integration")
        self.patch("fix/late", {"x.c": self.source("new", "C")})
        self.halfway("cherry-pick", "fix/late")
        (self.fork / "x.c").write_text(self.source("new", "B", "C"))
        self.shell("git add x.c && GIT_EDITOR=true git cherry-pick --continue")
        for _ in range(4):
            output = self.ok("status")
            if "To put it right" not in output:
                break
            self.follow_steps(output)
        self.assertEqual(self.show("fix/late:x.c"), self.source("new", "C").strip())
        self.assertIn("or a patch has them already: x.c.", output)

    def test_moving_a_patch_keeps_what_it_took_out_again(self) -> None:
        """Upstream does not have the line either, but without the second commit the patch would get it back."""
        self.git("switch", "-q", "-c", "fix/late", "develop")
        self.commit({"late.txt": "debug\nx\n"}, "add")
        self.commit({"late.txt": "x\n"}, "remove debug")
        self.commit({"app.txt": "debug\n1\n"}, "add to a file of upstream")
        self.commit({"app.txt": "1\n"}, "take it out again")
        self.commit({"logo.bin": "\0one"}, "logo")
        self.commit({"logo.bin": "\0two"}, "better logo")
        self.git("switch", "-q", "develop")
        for step in re.findall(r"^  \d+\. (.+)$", self.ok("status").partition("To put it right:")[2], re.MULTILINE):
            subprocess.run(["bash", "-ec", step], cwd=self.fork, env=self.env, check=True, capture_output=True)
        self.assertEqual([self.show(f"fix/late:{name}") for name in ("late.txt", "app.txt", "logo.bin")], ["x", "1", "\0two"])

    def test_a_newer_version_that_came_in_without_its_code(self) -> None:
        """develop had the code already, so the second pick only brought what was new. The code still counts as wanted."""
        def code(first: str = "", second: str = "") -> str:
            return f"int a(char *p)\n{{\n{first}\treturn 1;\n}}\n" + "int pad;\n" * 9 + f"int b(char *p)\n{{\n{second}\treturn 2;\n}}\n"
        check = "\tif (!p)\n\t\treturn -EINVAL;\n"
        self.upstream({"p.c": code()})
        self.ok("sync")
        self.git("merge", "-q", "--no-edit", "integration")
        self.patch("fix/first", {"p.c": code(first=check)})
        self.patch("fix/second", {"p.c": code(second=check)})
        self.git("cherry-pick", "fix/first")
        self.git("switch", "-q", "fix/first")
        (self.fork / "more.txt").write_text("x\n")
        self.git("add", "more.txt")
        self.git("commit", "-q", "--amend", "--no-edit")
        self.git("switch", "-q", "develop")
        self.git("cherry-pick", "fix/first")
        self.git("cherry-pick", "fix/second")
        self.assertNotIn("twice", self.ok("status"))

    def test_a_line_that_only_the_older_version_has(self) -> None:
        """It is in develop once, so it is not one of the two places to compare."""
        pad = "int pad;\n" * 9
        self.upstream({"p.c": pad})
        self.ok("sync")
        self.git("merge", "-q", "--no-edit", "integration")
        self.commit({"p.c": "only_first();\nshared_one();\nshared_two();\n" + pad}, "both")
        (self.fork / "p.c").write_text((self.fork / "p.c").read_text() + "shared_one();\nshared_two();\n")
        self.git("commit", "-qa", "-C", "HEAD")
        output = self.ok("status")
        self.assertNotIn("Traceback", output)
        self.assertIn("in p.c, lines 2 and 13", output)

    def test_the_improved_version_is_never_the_older_one(self) -> None:
        """It starts from newer code of upstream. Moving it onto the older one would be the wrong way round."""
        self.patch("fix/c", {"c.txt": "c\n"}, start="fix/b")
        self.upstream({"other.txt": "x\n"})
        self.ok("sync")
        self.git("switch", "-q", "fix/b")
        (self.fork / "more.txt").write_text("improved\n")
        self.git("add", "more.txt")
        self.git("commit", "-q", "--amend", "--no-edit")
        self.git("rebase", "-q", "upstream-mirror")
        self.git("switch", "-q", "develop")
        self.assertNotIn("LEFT OUT", self.tool("build")[1])

    def test_a_patch_branch_that_has_its_code_twice(self) -> None:
        """Then a build has it twice too, and nothing differs from develop."""
        old = self.git("rev-parse", "fix/b")
        self.upstream({"x.c": self.source("new")})
        self.ok("sync")
        self.git("merge", "-q", "--no-edit", "integration")
        self.git("rebase", "-q", "upstream-mirror", "fix/b")
        self.git("cherry-pick", old)
        self.git("switch", "-q", "develop")
        self.git("merge", "-q", "--no-edit", "fix/b")
        self.assertEqual(self.show("develop:x.c").count("#elif B"), 2)
        self.assertIn("develop has the code of a commit twice", self.ok("status"))

    def test_a_change_that_still_fits_somewhere_is_not_there_for_sure(self) -> None:
        """Otherwise a patch would be called landed, and its branch deleted."""
        above, below = "".join(f"a{n}\n" for n in range(5)), "".join(f"b{n}\n" for n in range(5))
        self.upstream({"p.c": above + below})
        self.ok("sync")
        self.patch("fix/p", {"p.c": f"{above}check();\n{below}"})
        self.upstream({"p.c": f"{above}check();\n{below}{above}{below}"})
        self.ok("sync")
        self.assertNotRegex(self.tool("check")[1], r"fix/p.*landed")

    def test_two_copies_that_no_command_can_tell_apart(self) -> None:
        """The branch is gone, and both copies were changed. Moving one into a patch would be wrong, so a person has to look."""
        self.upstream({"x.c": self.source("new")})
        self.ok("sync")
        self.git("merge", "-q", "--no-edit", "integration")
        for _ in range(2):
            self.git("cherry-pick", "fix/b")
        self.git("branch", "-D", "fix/b")
        text = (self.fork / "x.c").read_text().replace("B_flush();", "B_one();", 1)
        self.commit({"x.c": text[::-1].replace(";)(hsulf_B", ";)(owt_B", 1)[::-1]}, "change both")
        output = self.ok("status")
        self.assertIn("develop has the code of a commit twice", output)
        self.assertRegex(output, r"x\.c, lines \d+ and \d+")
        self.assertNotIn("git apply", output)

    def test_the_names_of_patches_that_share_a_commit_do_not_matter(self) -> None:
        wanted = self.stacked("fix/a-second")
        self.git("cherry-pick", "upstream-mirror..fix/a-second")
        self.assertNotIn("warning:", self.ok("status"))
        self.ok("build")
        self.assertEqual(self.show("candidate:x.c") + "\n", wanted)

    def test_own_lines_like_those_of_a_patch_are_stray_work(self) -> None:
        """A few lines in common are no second copy, and must not be deleted."""
        self.git("cherry-pick", "fix/b")
        self.commit({"x.c": self.source("old", "B") + "int more(void)\n{\n\treturn 1;\n}\n"}, "my own")
        output = self.ok("status")
        self.assertIn("develop has changes that are in no patch branch", output)
        self.assertNotIn("twice", output)

    def test_status_says_how_to_merge_what_upstream_took(self) -> None:
        self.git("cherry-pick", "fix/b")
        self.upstream({"x.c": self.source("old", "B")}, "the same, squashed")
        self.upstream({"x.c": self.source("new", "B")})
        output = self.ok("sync")
        self.assertIn("would get, with a plain merge of integration, the code of a commit twice", output)
        self.assert_repaired()

    def test_status_repairs_code_that_is_there_twice(self) -> None:
        self.git("cherry-pick", "fix/b")
        self.upstream({"x.c": self.source("old", "B")}, "the same, squashed")
        self.upstream({"x.c": self.source("new", "B")})
        self.ok("sync")
        self.git("merge", "-q", "--no-edit", "integration")
        self.assertEqual(self.show("develop:x.c").count("#elif B"), 2)
        self.assertIn("develop has the code of a commit twice", self.ok("status"))
        self.assert_repaired()

    def test_status_repairs_a_patch_picked_and_merged(self) -> None:
        self.upstream({"x.c": self.source("new")})
        self.ok("sync")
        self.git("merge", "-q", "--no-edit", "integration")
        self.git("cherry-pick", "fix/b")
        self.git("merge", "-q", "--no-edit", "fix/b")
        self.assertEqual(self.show("develop:x.c").count("#elif B"), 2)
        self.assertIn("develop has the code of a commit twice", self.ok("status"))
        for step in re.findall(r"^  \d+\. (.+)$", self.ok("status"), re.MULTILINE):
            subprocess.run(["bash", "-ec", step], cwd=self.fork, env=self.env, check=True, capture_output=True)
        self.assertEqual(self.show("develop:x.c") + "\n", self.source("new", "B"))
        self.assertNotIn("warning:", self.ok("status"))


class BuildTest(PatchCase):
    def test_builds_from_integration_and_every_patch(self) -> None:
        self.patch("fix/a", {"a.txt": "x\n"})
        self.patch("feat/b", {"b.txt": "x\n"})
        self.assertIn("develop differs from it in 2 files", self.ok("build"))
        files = self.git("ls-tree", "--name-only", "candidate").splitlines()
        self.assertTrue({"a.txt", "b.txt", "workbench.toml"} <= set(files))
        subjects = self.git("log", "--first-parent", "--format=%s", "integration..candidate").splitlines()
        self.assertEqual(subjects, ["Merge fix/a", "Merge feat/b"])
        self.git("branch", "-f", "develop", "candidate")
        self.assertIn("develop has the same content", self.ok("build"))
        self.assert_no_leftovers()

    def test_order_and_stacked_patches(self) -> None:
        self.configure(CONFIG + '[patches]\norder = ["fix/z"]\n')
        self.patch("fix/z", {"app.txt": "z\n"})
        self.patch("fix/a-on-z", {"app.txt": "a on z\n"}, start="fix/z")
        self.ok("build")
        self.assertEqual(self.show("candidate:app.txt"), "a on z")

    def test_order_naming_no_branch(self) -> None:
        self.configure(CONFIG + '[patches]\norder = ["fix/typo"]\n')
        self.assertIn("order names no patch branch: fix/typo", self.fails("build"))
        self.assert_no_leftovers()

    def test_conflicting_patch_is_left_out_and_explained(self) -> None:
        self.patch("fix/a", {"app.txt": "a\n"})
        self.patch("fix/b", {"app.txt": "b\n"})
        self.patch("fix/c", {"c.txt": "c\n"})
        self.assertIn("LEFT OUT: fix/b, conflicts with fix/a", self.fails("build"))
        self.assertEqual(self.show("candidate:app.txt"), "a")
        self.assertEqual(self.show("candidate:c.txt"), "c")

    def test_resolution_is_recorded_and_replayed(self) -> None:
        self.patch("fix/a", {"app.txt": "a\n"})
        self.patch("fix/b", {"app.txt": "b\n"})
        self.assertIn("fix/b conflicts in: app.txt", self.fails("build", "--resolve"))
        self.assertIn("uncommitted work", self.fails("build"))
        self.commit({"app.txt": "a and b\n"}, "resolve", self.staged("build"))
        self.assertIn("previous resolution", self.ok("build"))
        self.assertEqual(self.show("candidate:app.txt"), "a and b")
        self.assert_no_leftovers()

    def test_bisects_to_the_patch_that_breaks_a_gate(self) -> None:
        for name in "abcdef":
            self.patch(f"fix/{name}", {"broken-test" if name == "d" else f"{name}.txt": "x\n"})
        output = self.fails("build")
        self.assertIn("pass up to fix/c and fail once fix/d is merged", output)
        self.assertEqual(self.git("branch", "--list", "candidate"), "")
        self.assert_no_leftovers()

    def test_commits_made_on_candidate_are_not_discarded(self) -> None:
        self.patch("fix/a", {"a.txt": "x\n"})
        self.ok("build")
        self.ok("build")
        self.git("switch", "-q", "candidate")
        mine = self.commit({"mine.txt": "x\n"}, "my work")
        self.assertIn("did not make", self.fails("build"))
        self.assertEqual(self.sha("candidate"), mine)
        self.assert_no_leftovers()

    def test_a_patch_cannot_change_protected_files(self) -> None:
        self.patch("fix/readme", {"README.md": "patched\n", "a.txt": "x\n"})
        self.ok("build")
        self.assertEqual(self.show("candidate:README.md"), "fork")
        self.assertEqual(self.show("candidate:a.txt"), "x")


class RenamedForkTest(PatchCase):
    """A fork that is published under a name of its own."""

    def documented_gate(self, name: str) -> str:
        guide = (TOOL.parents[1] / "docs/fork/guide.md").read_text(encoding="utf-8")
        gate = next(block for block in guide.split("```") if f'name = "{name}"' in block)
        return textwrap.dedent(gate.removeprefix("toml"))

    def test_an_address_of_upstream_does_not_come_back(self) -> None:
        self.configure(self.documented_gate("contacts"))
        self.commit({"LICENSE": "https://github.com/owner/project\n"}, "credit where it belongs")
        self.ok("gates")
        self.upstream({"help.txt": "Report bugs at https://github.com/Owner/Project/issues\n"})
        self.assertIn("help.txt:1:Report bugs", self.fails("sync", "--no-compare"))
        self.commit({"help.txt": "Report bugs at https://github.com/me/fork/issues\n"}, "Reports come here", self.staged())
        self.ok("sync", "--continue")
        self.assertIn("me/fork", self.show("integration:help.txt"))

    def test_upstream_and_patches_follow_the_new_name(self) -> None:
        body = "".join(f"def f{i}():\n    return {i}\n\n" for i in range(20))
        old = {"oldname/core.py": 'NAME = "oldname"\n\n' + body, "oldname/cli.py": "import oldname.core\n\n" + body}
        self.upstream(old)
        self.ok("sync")
        self.git("mv", "oldname", "newname")
        self.commit({name.replace("old", "new"): text.replace("oldname", "newname") for name, text in old.items()}, "Rename")
        self.configure(self.documented_gate("old-name"))
        self.patch("fix/f3", {"oldname/core.py": old["oldname/core.py"].replace("return 3\n", "return 33\n")})

        self.upstream({
            "oldname/core.py": old["oldname/core.py"].replace("return 15\n", "return 1515\n"),
            "oldname/extra.py": "import oldname.core\n",
        })
        output = self.fails("sync", "--no-compare")
        self.assertIn("newname/extra.py:1:import oldname.core", output)
        self.assertIn("Path updated: oldname/extra.py", output)
        self.commit({"newname/extra.py": "import newname.core\n"}, "Rename", self.staged())
        self.ok("sync", "--continue")
        self.assertIn("return 1515", self.show("integration:newname/core.py"))
        self.assertEqual(self.git("ls-tree", "integration", "--", "oldname"), "")

        self.assertEqual(self.checked()["fix/f3"]["state"], "applies")
        self.ok("build")
        self.assertIn("return 33\n", self.show("candidate:newname/core.py") + "\n")


class ByHandTest(PatchCase):
    """Somebody merges upstream into develop with Git alone, which skips the gates and the protected files."""

    def test_a_release_with_upstream_merged_by_hand_is_refused(self) -> None:
        self.git("branch", "-f", "main", "upstream-mirror")
        self.git("switch", "-q", "develop")
        self.assertNotIn("without sync", self.ok("status"))
        self.upstream({"app.txt": "2\n"})
        self.git("fetch", "-q", "upstream")
        self.git("merge", "-q", "--no-edit", "upstream/main")
        self.assertIn("without sync", self.ok("status"))
        self.assertNotIn("in no patch branch", self.ok("status"))  # Upstream's files are nobody's patch.
        before = self.sha("main")
        self.assertIn("without sync", self.fails("release", "--tag", "v1"))
        self.assertEqual(self.sha("main"), before)
        # The way on that the message names.
        self.ok("sync")
        self.git("merge", "-q", "--no-edit", "integration")
        self.assertNotIn("without sync", self.ok("release", "--tag", "v1"))
        self.assertEqual(self.show("main:app.txt"), "2")

    def test_upstream_merged_into_integration_by_hand_is_reported(self) -> None:
        self.git("switch", "-q", "integration")
        self.upstream({"app.txt": "2\n"})
        self.git("fetch", "-q", "upstream")
        self.git("merge", "-q", "--no-edit", "upstream/main")
        self.assertNotIn("without sync", self.ok("status"))  # Without any LKG tag, nothing says what is old.
        self.git("tag", "LKG-start", "integration^1")
        output = self.ok("status")
        self.assertIn("warning: integration has taken commits of upstream without sync", output)
        for step in re.findall(r"^  \d\. (.+)$", output, re.MULTILINE):
            done = subprocess.run(["bash", "-e", "-c", step.replace("python3 tooling/workbench.py", f"'{sys.executable}' '{TOOL}'")],
                                  cwd=self.fork, env=self.env, capture_output=True, text=True, check=False)
            self.assertEqual(done.returncode, 0, step + done.stdout + done.stderr)
        self.assertNotIn("warning:", self.ok("status"))

    def test_what_sync_merged_without_a_tag_is_not_reported(self) -> None:
        self.git("tag", "LKG-start", "integration")
        self.upstream({"app.txt": "2\n"})
        self.ok("sync", "--skip", "test")
        self.assertNotIn("without sync", self.ok("status"))

    def test_a_release_after_a_rollback_is_not_refused(self) -> None:
        self.git("branch", "-f", "main", "upstream-mirror")
        self.git("tag", "LKG-start", "integration")
        self.upstream({"app.txt": "2\n"})
        self.ok("sync")
        self.git("switch", "-q", "develop")
        self.git("merge", "-q", "integration")
        self.git("branch", "-f", "integration", "LKG-start")  # By hand, as rollback refuses this.
        self.commit({"mine.txt": "x\n"}, "more work")
        self.assertNotIn("without sync", self.ok("release", "--tag", "v1"))

    def test_a_patch_that_was_taken_back_is_not_in_develop(self) -> None:
        self.patch("fix/a", {"a.txt": "x\n"})
        self.git("switch", "-q", "develop")
        self.git("cherry-pick", "upstream-mirror..fix/a")
        self.assertEqual(self.checked()["fix/a"]["in_develop"], "yes")
        self.git("revert", "--no-edit", "HEAD")
        self.assertEqual(self.checked()["fix/a"]["in_develop"], "no")


class RemoveTest(PatchCase):
    def test_a_patch_can_be_removed_as_the_guide_says(self) -> None:
        self.patch("fix/keep", {"keep-me.txt": "x\n"})
        self.patch("fix/thing", {"thing.txt": "x\n"}, commits=2)
        self.git("push", "-q", "origin", "fix/thing")
        self.git("fetch", "-q", "origin")
        self.git("branch", "-f", "main", "upstream-mirror")
        self.git("switch", "-q", "develop")
        for name in ("fix/keep", "fix/thing"):
            self.git("cherry-pick", f"upstream-mirror..{name}")
        self.ok("release", "--tag", "v1")
        guide = (TOOL.parents[1] / "docs/fork/guide.md").read_text(encoding="utf-8")
        recipe = guide[guide.index("## Remove a patch"):].split("```bash\n")[1].split("```")[0].replace("python3 tooling/workbench.py", f"'{sys.executable}' '{TOOL}'")
        commits = self.git("log", "--format=%h", "-2", "develop").split()
        recipe = recipe.replace("<each commit of the patch, newest first>", " ".join(commits))
        self.git("push", "-q", "origin", "--delete", "fix/thing")
        done = subprocess.run(["bash", "-e", "-c", recipe], cwd=self.fork, env=self.env, capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("develop has the same content", done.stdout)
        self.ok("release", "--tag", "v2")
        self.assertEqual(self.git("ls-tree", "--name-only", "main", "--", "thing.txt", "step0.txt", "keep-me.txt"), "keep-me.txt")


class PatchInIntegrationTest(PatchCase):
    """The printed steps take patches out of integration again, and leave develop as it is."""

    def test_a_second_time(self) -> None:
        self.git("tag", "LKG-start", "integration")
        self.env["GIT_COMMITTER_DATE"] = "2026-01-01T00:00:00Z"
        self.patch("fix/a", {"a.txt": "x\n"})
        del self.env["GIT_COMMITTER_DATE"]
        self.git("switch", "-q", "develop")
        self.git("cherry-pick", "upstream-mirror..fix/a")
        for source in ("fix/a", "develop", "fix/a"):
            with self.subTest(source):
                self.git("switch", "-q", "integration")
                self.git("merge", "-q", "--no-ff", "--no-edit", source)
                self.git("switch", "-q", "develop")
                output = self.ok("status")
                self.assertIn("in integration too", output)
                self.follow_steps(output)
                self.assertNotIn("warning:", self.ok("status"))
                self.assertIn("develop has the same content", self.ok("build"))

    def test_however_they_got_there(self) -> None:
        ways = {
            "picked": "git switch -q integration; git cherry-pick upstream-mirror..fix/a",
            "merged": "git switch -q integration; git merge -q --no-ff --no-edit fix/a",
            "develop merged": "git switch -q integration; git merge -q --no-ff --no-edit develop",
            "forwarded to develop": "git switch -q integration; git merge -q --ff-only develop",
        }
        self.git("tag", "LKG-start", "integration")
        self.git("branch", "start", "integration")
        for taken in ("cherry-pick upstream-mirror..{0}", "merge -q --no-ff --no-edit {0}"):
            for again in ("", "git switch -q develop; git merge -q --no-edit integration"):
                for way, script in ways.items():
                    with self.subTest(way, taken=taken, again=bool(again)):
                        self.git("switch", "-q", "--detach", "start")
                        for branch in ("integration", "develop"):
                            self.git("branch", "-f", branch, "start")
                        for branch in self.git("for-each-ref", "--format=%(refname:short)", "refs/heads/fix").split():
                            self.git("branch", "-q", "-D", branch)
                        self.git("switch", "-q", "develop")
                        self.env["GIT_COMMITTER_DATE"] = "2026-01-01T00:00:00Z"
                        self.patch("fix/a", {"a.txt": "x\n"}, commits=2)
                        self.patch("fix/b", {"b.txt": "x\n"})
                        del self.env["GIT_COMMITTER_DATE"]
                        self.git("switch", "-q", "integration")
                        self.commit({"README.md": "the fork's own\n"}, "fork-only work")
                        for name in ("fix/a", "fix/b"):
                            done = subprocess.run(["bash", "-e", "-c", f"git switch -q develop; git {taken.format(name)}"], cwd=self.fork, env=self.env, capture_output=True, text=True, check=False)
                            self.assertEqual(done.returncode, 0, done.stderr)
                        self.git("merge", "-q", "--no-edit", "integration")
                        done = subprocess.run(["bash", "-e", "-c", f"{script}; {again or ':'}"], cwd=self.fork, env=self.env, capture_output=True, text=True, check=False)
                        self.assertEqual(done.returncode, 0, done.stderr)
                        self.git("switch", "-q", "develop")
                        before = self.git("rev-parse", "develop^{tree}")
                        output = self.ok("status")
                        self.assertIn("in integration too", output)
                        self.follow_steps(output)
                        self.assertNotIn("warning:", self.ok("status"))
                        self.assertEqual(self.git("rev-parse", "develop^{tree}"), before)
                        files = self.git("ls-tree", "--name-only", "integration").split()
                        self.assertNotIn("a.txt", files)
                        self.assertEqual(self.show("integration:README.md"), "the fork's own")
                        self.assertIn("develop has the same content", self.ok("build"))


class OwnConflictTest(PatchCase):
    """A patch conflicts with something that the fork itself changed on integration."""

    def setUp(self) -> None:
        super().setUp()
        self.git("tag", "LKG-start", "integration")
        self.patch("fix/a", {"app.txt": "1 patched\n"})
        self.git("switch", "-q", "integration")
        self.commit({"app.txt": "own\n"}, "the fork's own line")
        self.git("switch", "-q", "develop")
        self.git("merge", "-q", "--no-edit", "integration")

    def test_the_printed_steps_settle_it_without_changing_the_patch(self) -> None:
        before = self.sha("fix/a")
        output = self.fails("build")
        self.assertIn("LEFT OUT: fix/a, conflicts with integration", output)
        steps = re.findall(r"^  \d\. (.+)$", output, re.MULTILINE)
        self.assertEqual((steps[0], steps[-1]), ("python3 tooling/workbench.py build --resolve", "python3 tooling/workbench.py build"))
        folder = re.search(r"Resolve and commit in (.+), then run", self.fails("build", "--resolve"))
        self.assertIsNotNone(folder)
        (Path(folder[1]) / "app.txt").write_text("own patched\n")
        self.git("add", "app.txt", cwd=Path(folder[1]))
        self.git("commit", "-q", "--no-edit", cwd=Path(folder[1]))
        self.assertIn("merged: fix/a", self.ok("build"))
        self.assertEqual((self.show("candidate:app.txt"), self.sha("fix/a")), ("own patched", before))

    def test_a_patch_from_the_wrong_branch_is_moved_back_with_its_own_commits_alone(self) -> None:
        self.assertNotIn("warning:", self.ok("status"))
        self.patch("fix/other", {"other.txt": "x\n"})
        self.git("switch", "-q", "develop")
        self.git("cherry-pick", "fix/other")
        for start in ("integration", "develop"):
            for take in ("cherry-pick", "merge"):
                with self.subTest(start=start, take=take):
                    name = f"fix/{start}-{take}"
                    # In the same second, a cherry-pick onto the same commit gives the same commit.
                    self.env["GIT_COMMITTER_DATE"] = "2026-01-01T00:00:00Z"
                    self.patch(name, {f"{start}-{take}.txt": "x\n"}, start=start)
                    self.git("switch", "-q", name)
                    self.commit({f"{start}-{take}.txt": "more\n"}, "more")
                    del self.env["GIT_COMMITTER_DATE"]
                    self.git("switch", "-q", "develop")
                    if take == "merge":
                        self.git("merge", "-q", "--no-ff", "--no-edit", name)
                    else:
                        self.git("cherry-pick", f"{start}..{name}")
                    output = self.ok("status")
                    self.assertIn(f"warning: {name} contains commits of", output)
                    self.follow_steps(output)
                    self.assertNotIn("warning:", self.ok("status"))
                    self.assertEqual(self.git("rev-list", "--count", f"upstream-mirror..{name}"), "2")

    def test_a_patch_that_develop_was_forwarded_to_is_not_emptied(self) -> None:
        self.patch("fix/b", {"b.txt": "x\n"}, start="develop")
        self.git("switch", "-q", "develop")
        self.git("merge", "-q", "--ff-only", "fix/b")
        output = self.ok("status")
        self.assertIn("warning: fix/b contains commits of", output)
        self.assertNotIn("git rebase --onto", output)

    def test_a_patch_that_merged_develop_gets_no_step_that_takes_everything_along(self) -> None:
        self.patch("fix/other", {"other.txt": "x\n"})
        self.git("switch", "-q", "develop")
        self.git("cherry-pick", "fix/other")
        self.patch("fix/b", {"b.txt": "x\n"})
        self.git("switch", "-q", "fix/b")
        self.git("merge", "-q", "--no-edit", "develop")
        self.commit({"b.txt": "more\n"}, "more")
        self.git("switch", "-q", "develop")
        output = self.ok("status")
        self.assertIn("warning: fix/b contains commits of", output)
        self.assertNotIn("git rebase --onto", output)


class RememberedTest(PatchCase):
    def test_what_protection_decides_is_not_remembered_for_other_merges(self) -> None:
        """Git reuses recorded resolutions in every merge of the clone, without leaving a mark in the file."""
        self.patch("fix/a", {"README.md": "of develop\n", "a.txt": "x\n"})
        self.git("switch", "-q", "integration")
        self.commit({"README.md": "of integration\n"}, "own")
        self.git("switch", "-q", "develop")
        self.ok("build")
        self.assertEqual(self.show("candidate:README.md"), "of integration")
        self.commit({"README.md": "of develop\n"}, "stray")
        subprocess.run(["git", "merge", "--no-edit", "integration"], cwd=self.fork, env=self.env, capture_output=True, check=False)
        text = (self.fork / "README.md").read_text()
        self.assertIn("<<<<<<<", text)
        self.assertIn("of develop", text)


class RepairTest(PatchCase):
    """What careless work leaves behind, repaired with nothing but the printed steps."""

    def setUp(self) -> None:
        super().setUp()
        self.git("branch", "-f", "main", "upstream-mirror")
        self.git("switch", "-q", "develop")

    def test_edits_on_develop_get_a_branch(self) -> None:
        (self.fork / "app.txt").write_text("mine\n")
        (self.fork / "new.txt").write_text("mine\n")
        self.git("add", "new.txt")
        self.assertRegex(self.settle()[0], "^app.txt, new.txt changed on develop, and not committed")
        self.assertEqual(self.git("branch", "--show-current"), "develop")
        self.assertEqual(self.git("diff", "--name-only", "upstream-mirror", "fix/found").split(), ["app.txt", "new.txt"])

    def test_new_files_beside_the_edits_are_named(self) -> None:
        """'git commit -am' leaves them out without a word."""
        (self.fork / "app.txt").write_text("mine\n")
        (self.fork / "new.txt").write_text("mine\n")
        output = self.ok("status")
        self.assertRegex(output, "Git does not know these new files yet, .*: new.txt")
        (self.fork / "new.txt").unlink()
        self.assertNotIn("does not know", self.ok("status"))

    def test_edits_that_belong_to_the_fork_start_from_integration(self) -> None:
        (self.fork / "README.md").write_text("mine\n")
        self.assertIn("git switch -c fork/<name> integration", self.settle()[0])
        self.assertEqual(self.git("diff", "--name-only", "integration", "fork/found"), "README.md")

    def test_edits_that_fit_nowhere_else_are_committed_first(self) -> None:
        self.commit({"app.txt": "1\nstray\n"}, "stray")
        (self.fork / "app.txt").write_text("1\nstray, and more\n")
        self.assertIn("do not fit on upstream-mirror", self.settle()[0])
        self.assertEqual(self.show("fix/found:app.txt"), "1\nstray, and more")

    def test_edits_elsewhere_are_not_named(self) -> None:
        self.git("switch", "-q", "integration")
        (self.fork / "README.md").write_text("mine\n")
        self.assertNotIn("warning:", self.ok("status"))

    def test_a_stopped_command_comes_first(self) -> None:
        self.patch("fix/a", {"app.txt": "a\n"})
        self.commit({"app.txt": "b\n"}, "stray")
        for command in (("merge", "fix/a"), ("cherry-pick", "fix/a")):
            with self.subTest(command[0]):
                self.halfway(*command)
                output = self.ok("status")
                self.assertIn(f"warning: A 'git {command[0]}' has stopped", output)
                self.assertEqual(output.count("warning:"), 1)
                (self.fork / "app.txt").write_text("a and b\n")
                self.git("add", "app.txt")
                self.git(command[0], "--abort")

    def test_a_renewal_that_conflicts_with_upstream(self) -> None:
        self.patch("fix/a", {"app.txt": "of the patch\n"})
        self.git("switch", "-q", "integration")
        self.git("merge", "-q", "--no-edit", "fix/a")
        self.upstream({"app.txt": "of upstream\n"})
        self.git("switch", "-q", "develop")
        self.tool("sync")  # Stops at the conflict, and has moved the mirror.
        output = self.ok("status")
        self.assertIn("fix/a is in integration too", output)
        self.assertIn("If a step stops with CONFLICT", output)
        for step in re.findall(r"^  \d+\. (.+)$", output, re.MULTILINE):
            done = subprocess.run(["bash", "-ec", step], cwd=self.fork, env=self.env, check=False, capture_output=True, text=True)
            if "git rebase" in step:
                self.assertIn("CONFLICT", done.stdout)
                (self.fork / "app.txt").write_text("of both\n")
                self.git("add", "app.txt")
                for script in (re.findall(r"'(GIT_EDITOR=true git rebase[^']*)'", output)[0], step):
                    subprocess.run(["bash", "-ec", script], cwd=self.fork, env=self.env, check=True, capture_output=True)
            else:
                self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.show("fix/a:app.txt"), "of both")

    def test_a_stopped_merge_of_upstream_is_dropped(self) -> None:
        """Finished by hand, it would mix the text of upstream into files that sync protects."""
        self.commit({"README.md": "own\n"}, "own")
        self.settle()
        self.upstream({"README.md": "of upstream\n"})
        self.git("fetch", "-q", "upstream")
        self.halfway("merge", "upstream/main")
        output = self.ok("status")
        self.assertIn("with commits of upstream has stopped in this checkout", output)
        self.assertNotIn("merge --continue", output)
        self.settle()
        self.assertEqual(self.git("status", "--short"), "")
        self.assertEqual(self.show("develop:README.md"), "own")

    def test_a_merge_with_upstream_that_stopped_after_a_sync(self) -> None:
        """integration has these commits by now, but develop would get the README of upstream."""
        self.upstream({"README.md": "of upstream\n"})
        self.ok("sync")
        done = subprocess.run(["git", "merge", "--no-edit", "upstream/main"], cwd=self.fork, env=self.env, capture_output=True, check=False)
        self.assertEqual(done.returncode, 1)
        output = self.ok("status")
        self.assertIn("Do not finish it", output)
        self.settle()
        self.assertNotIn("of upstream", self.show("develop:README.md"))

    def test_the_same_lines_on_develop_and_integration(self) -> None:
        """In silence, the rebuild would take the text of integration, and the text of develop would be lost."""
        self.commit({"README.md": "of develop\n"}, "stray")
        self.git("switch", "-q", "integration")
        self.commit({"README.md": "of integration\n"}, "own")
        self.git("switch", "-q", "develop")
        output = self.ok("status")
        self.assertIn("warning: develop and integration changed the same lines in README.md", output)
        self.halfway("merge", "--no-edit", "integration")
        (self.fork / "README.md").write_text("of integration\nof develop\n")
        self.git("add", "README.md")
        self.git("commit", "-q", "--no-edit")
        self.assertIn("in no patch branch", self.settle()[0])
        self.assertEqual(self.show("integration:README.md"), "of integration\nof develop")
        self.assertIn("develop has the same content", self.ok("build"))

    def test_a_reverted_merge_does_not_reach_develop(self) -> None:
        self.commit({"README.md": "of develop\n"}, "stray")
        self.git("switch", "-q", "integration")
        self.git("merge", "-q", "--no-ff", "--no-edit", "develop")
        self.git("revert", "--no-edit", "-m", "1", "HEAD")
        self.git("switch", "-q", "develop")
        self.assertIn("integration reverted a merge of develop", self.settle()[0])
        self.assertEqual(self.show("develop:README.md"), "of develop")
        self.assertEqual(self.show("integration:README.md"), "of develop")

    def test_a_reverted_merge_from_the_history_of_develop(self) -> None:
        """integration was moved forward to develop, so the merge that it reverted brought its own work."""
        self.commit({"mine.txt": "x\n"}, "stray")
        self.git("switch", "-q", "integration")
        self.commit({"README.md": "own\n"}, "own")
        self.git("switch", "-q", "develop")
        self.git("merge", "-q", "--no-edit", "integration")
        self.git("switch", "-q", "integration")
        self.git("merge", "-q", "--ff-only", "develop")
        self.git("revert", "--no-edit", "-m", "1", "HEAD")
        self.git("switch", "-q", "develop")
        self.assertIn("integration reverted a merge of develop", self.settle()[0])
        self.assertEqual(self.show("develop:README.md"), "own")
        self.assertEqual(self.show("integration:README.md"), "own")

    def test_a_fork_branch_that_integration_took_back_on_purpose(self) -> None:
        self.git("switch", "-q", "-c", "fork/a", "integration")
        self.commit({"README.md": "own\n"}, "own")
        self.git("switch", "-q", "integration")
        self.git("merge", "-q", "--no-ff", "--no-edit", "fork/a")
        self.git("revert", "--no-edit", "-m", "1", "HEAD")
        self.git("switch", "-q", "develop")
        self.assertNotIn("warning:", self.ok("status"))

    def test_lines_in_common_do_not_make_a_patch_a_part_of_develop(self) -> None:
        """Otherwise the lines that only the patch has look like lines that develop removed."""
        self.commit({"app.txt": "1\nstray\n"}, "stray")
        self.patch("fix/a", {"app.txt": "1\nstray\nmore\n"})
        self.settle()
        self.assertEqual(self.show("fix/a:app.txt"), "1\nstray\nmore")

    def test_work_on_lines_that_only_integration_has_goes_there(self) -> None:
        self.git("switch", "-q", "integration")
        self.commit({"app.txt": "1\nown\n"}, "own")
        self.git("switch", "-q", "develop")
        self.git("merge", "-q", "--no-edit", "integration")
        self.commit({"app.txt": "1\nown, and more\n"}, "stray")
        self.settle()
        self.assertEqual(self.show("integration:app.txt"), "1\nown, and more")

    def test_a_commit_on_the_mirror_gets_a_branch(self) -> None:
        clean = self.sha("upstream-mirror")
        self.git("switch", "-q", "upstream-mirror")
        self.commit({"mine.txt": "x\n"}, "in the wrong place")
        self.git("switch", "-q", "develop")
        self.assertIn("1 commit on upstream-mirror is not of upstream", self.settle()[0])
        self.assertEqual(self.sha("upstream-mirror"), clean)
        self.assertEqual(self.git("diff", "--name-only", "upstream-mirror", "fix/found"), "mine.txt")
        self.ok("sync")

    def test_a_rewritten_upstream_is_not_taken_for_a_commit_on_the_mirror(self) -> None:
        self.upstream({"old.txt": "x\n"})
        self.ok("sync")
        self.git("reset", "-q", "--hard", "HEAD~1", cwd=self.up)
        self.upstream({"new.txt": "x\n"})
        self.git("fetch", "-q", "upstream")
        self.assertNotIn("not of upstream", self.ok("status"))

    def test_a_patch_that_changed_after_develop_took_it(self) -> None:
        """What only the new version has is not something that develop deleted."""
        self.patch("fix/a", {"app.txt": "1\na\n"})
        self.git("cherry-pick", "fix/a")
        self.git("switch", "-q", "fix/a")
        (self.fork / "app.txt").write_text("1\na\nmore\n")
        (self.fork / "new.txt").write_text("x\n")
        self.git("add", ".")
        self.git("commit", "-q", "--amend", "--no-edit")
        self.git("switch", "-q", "develop")
        self.assertNotIn("warning:", self.ok("status"))
        self.commit({"mine.txt": "x\n"}, "stray")
        self.assertRegex(self.settle()[0], "not on integration: mine.txt\\. ")

    def test_changes_inside_a_merge_move_with_the_patch(self) -> None:
        self.patch("fix/a", {"a.txt": "x\n"})
        self.git("switch", "-q", "fix/a")
        self.git("merge", "-q", "--no-commit", "--no-ff", "develop")
        self.commit({"hidden.txt": "x\n"}, "Merge develop, and more")
        self.git("switch", "-q", "develop")
        self.settle()
        self.assertEqual(self.git("diff", "--name-only", "upstream-mirror", "fix/a").split(), ["a.txt", "hidden.txt"])

    def test_copies_of_the_fork_s_own_commits_in_a_patch(self) -> None:
        """A rebase onto integration and back copies them. The originals must stay in integration."""
        self.git("switch", "-q", "integration")
        self.commit({"README.md": "own\n"}, "own")
        self.git("switch", "-q", "develop")
        self.git("merge", "-q", "--no-edit", "integration")
        before = self.sha("integration")
        self.patch("fix/a", {"a.txt": "x\n"})
        self.upstream({"u.txt": "x\n"})
        self.git("fetch", "-q", "upstream")
        self.env["GIT_COMMITTER_DATE"] = "2026-01-01T00:00:00Z"
        self.git("rebase", "-q", "integration", "fix/a")
        self.git("rebase", "-q", "upstream/main", "fix/a")
        self.git("switch", "-q", "develop")
        self.assertIn("fix/a contains commits of the fork", self.settle()[0])
        self.assertEqual(self.sha("integration"), before)
        self.assertEqual(self.git("diff", "--name-only", "upstream-mirror", "fix/a"), "a.txt")

    def test_a_protected_file_in_a_patch_is_not_safe_there(self) -> None:
        """A build keeps the version of integration, whatever the patch says."""
        self.patch("fix/a", {"README.md": "better\n", "a.txt": "x\n"})
        self.git("merge", "-q", "--no-edit", "-X", "theirs", "fix/a")
        self.assertRegex(self.settle()[0], "not on integration: README.md\\. ")
        self.assertEqual(self.show("integration:README.md"), "better")
        self.assertIn("develop has the same content", self.ok("build"))

    def settled_by_hand(self, end: str = "\n") -> list[str]:
        """develop has settled a conflict between a patch and integration. Returns the lines of the file."""
        lines = ["Git ends no line \r or \f here", *(f"line {number}" for number in range(1, 40))]
        self.upstream({"long.txt": "".join(line + end for line in lines)})
        self.ok("sync")
        self.git("merge", "-q", "--no-edit", "integration")
        self.patch("fix/a", {"long.txt": "".join(line + end for line in [*lines[:5], "of the patch", *lines[6:]])})
        self.upstream({"long.txt": "".join(line + end for line in [*lines[:5], "of upstream", *lines[6:]])})
        self.ok("sync")
        self.git("merge", "-q", "--no-edit", "fix/a")
        self.halfway("merge", "--no-edit", "integration")
        lines[5] = "of both"
        self.write(lines, end)
        self.git("commit", "-q", "-a", "--no-edit")
        return lines

    def write(self, lines: list[str], end: str) -> None:
        (self.fork / "long.txt").write_bytes("".join(line + end for line in lines).encode())

    def test_stray_work_in_a_file_with_a_settled_conflict(self) -> None:
        """The place of the conflict can have any content. The rest of the file cannot."""
        for end in ("\n", "\r\n"):
            with self.subTest(end):
                if end == "\r\n":
                    self.doCleanups()
                    self.setUp()
                lines = self.settled_by_hand(end)
                self.assertNotIn("warning:", self.ok("status"))
                lines[30] = "stray"
                self.write(lines, end)
                self.git("commit", "-q", "-a", "-m", "stray")
                self.assertRegex(self.settle()[0], "not on integration: long.txt\\. ")
                changed = [line for line in self.git("diff", "-U0", "upstream-mirror", "fix/found").splitlines() if line[:1] in "+-"][2:]
                self.assertEqual([line.rstrip("\r") for line in changed], ["-line 30", "+stray"])

    def test_a_patch_that_had_a_conflict_with_stray_work(self) -> None:
        self.commit({"app.txt": "1\nstray\n"}, "stray")
        self.patch("fix/a", {"app.txt": "1\nof the patch\n"})
        self.halfway("cherry-pick", "fix/a")
        (self.fork / "app.txt").write_text("1\nstray\nof the patch\n")
        self.git("-c", "core.editor=true", "commit", "-q", "-a", "--no-edit")
        self.assertIn("not on integration: app.txt. ", self.ok("status"))

    def test_a_file_of_a_patch_that_develop_deleted(self) -> None:
        """upstream-mirror does not have the file, so there is nothing to delete on a branch from there."""
        self.patch("fix/a", {"a.txt": "x\n", "b.txt": "x\n"})
        self.git("cherry-pick", "fix/a")
        self.commit({"a.txt": None}, "stray")
        self.assertIn("git switch fix/a && ", self.settle()[0])
        self.assertEqual(self.git("diff", "--name-only", "upstream-mirror", "fix/a"), "b.txt")

    def test_a_file_of_a_patch_that_integration_renamed(self) -> None:
        self.env["GIT_COMMITTER_DATE"] = "2026-01-01T00:00:00Z"  # In the same second, the renewed patch would be the same commit.
        self.patch("fix/a", {"a.txt": "".join(f"{number}\n" for number in range(20))})
        del self.env["GIT_COMMITTER_DATE"]
        self.git("merge", "-q", "--no-ff", "--no-edit", "fix/a")
        self.git("switch", "-q", "integration")
        self.git("merge", "-q", "--ff-only", "develop")
        self.git("mv", "a.txt", "moved.txt")
        self.git("commit", "-q", "-m", "own")
        self.git("switch", "-q", "develop")
        self.settle()
        self.git("merge", "-q", "--no-edit", "integration")
        self.assertEqual(self.git("ls-tree", "--name-only", "develop", "--", "a.txt", "moved.txt"), "moved.txt")
        self.assertIn("develop has the same content", self.ok("build"))

    def test_a_settled_conflict_about_a_deleted_file(self) -> None:
        self.patch("fix/a", {"app.txt": "better\n"})
        self.git("cherry-pick", "fix/a")
        self.upstream({"app.txt": None, "other.txt": "x\n"})
        self.ok("sync")
        self.halfway("merge", "--no-edit", "integration")
        self.git("add", "app.txt")
        self.git("commit", "-q", "--no-edit")
        self.assertNotIn("warning:", self.ok("status"))

    def test_work_that_was_added_to_a_copy_stays_in_the_patch(self) -> None:
        self.git("switch", "-q", "integration")
        self.commit({"README.md": "own\n"}, "own")
        self.git("switch", "-q", "develop")
        self.patch("fix/a", {"a.txt": "x\n"})
        self.git("switch", "-q", "fix/a")
        self.halfway("cherry-pick", "integration")
        (self.fork / "README.md").write_text("own\n")
        (self.fork / "b.txt").write_text("x\n")
        self.git("add", ".")
        self.git("-c", "core.editor=true", "cherry-pick", "--continue")
        self.git("switch", "-q", "develop")
        self.ok("status")
        self.settle()
        self.assertIn("b.txt", self.git("diff", "--name-only", "upstream-mirror", "fix/a").split())

    def test_a_commit_that_was_amended_into_something_else(self) -> None:
        """The same author, date and subject do not make it the same work."""
        self.patch("fix/a", {"a.txt": "x\n"})
        self.git("cherry-pick", "fix/a")
        self.git("switch", "-q", "fix/a")
        self.git("rm", "-q", "a.txt")
        (self.fork / "b.txt").write_text("y\n")
        self.git("add", "b.txt")
        self.git("commit", "-q", "--amend", "--no-edit")
        self.git("switch", "-q", "develop")
        self.assertRegex(self.settle()[0], "not on integration: a.txt\\. ")

    def test_a_changed_line_that_was_amended(self) -> None:
        self.patch("fix/a", {"app.txt": "first try\n"})
        self.git("cherry-pick", "fix/a")
        self.git("switch", "-q", "fix/a")
        (self.fork / "app.txt").write_text("second try\n")
        self.git("commit", "-q", "-a", "--amend", "--no-edit")
        self.git("switch", "-q", "develop")
        self.assertNotIn("warning:", self.ok("status"))

    def test_two_commits_with_the_same_subject(self) -> None:
        self.patch("fix/a", {"a.txt": "x\n"})
        self.git("cherry-pick", "fix/a")
        self.git("branch", "-D", "fix/a")
        self.env["GIT_AUTHOR_DATE"] = "2026-01-01T00:00:00Z"
        self.patch("fix/a", {"b.txt": "x\n"})
        self.assertRegex(self.settle()[0], "not on integration: a.txt\\. ")

    def test_a_moved_patch_leaves_out_what_upstream_has(self) -> None:
        self.patch("fix/a", {"a.txt": "x\n"}, start="develop")
        self.git("switch", "-q", "fix/a")
        self.commit({"b.txt": "x\n"}, "more")
        self.upstream({"a.txt": "x\n"})
        self.git("switch", "-q", "develop")
        self.ok("sync")
        self.git("merge", "-q", "--no-edit", "integration")
        self.settle()
        self.assertEqual(self.git("diff", "--name-only", "upstream-mirror", "fix/a"), "b.txt")

    def test_develop_on_a_newer_upstream_without_a_merge(self) -> None:
        """What upstream brought is no work of the fork, and must not be made into a patch."""
        self.upstream({"theirs.txt": "x\n"})
        self.git("fetch", "-q", "upstream")
        for how in ("rebase", "reset"):
            with self.subTest(how):
                self.git("reset", "-q", "--hard", "integration")
                self.commit({"mine.txt": "x\n"}, "stray")
                if how == "rebase":
                    self.git("rebase", "-q", "upstream/main")
                else:
                    self.git("reset", "-q", "--hard", "upstream/main")
                    self.git("merge", "-q", "--no-edit", "integration")
                output = self.ok("status")
                self.assertIn("warning: develop has taken commits of upstream without sync", output)
                self.assertNotIn("theirs.txt", output)
                self.assertIn("develop has taken commits of upstream", self.fails("release", "--tag", "v1"))

    def test_a_patch_on_a_newer_upstream_brings_it_along(self) -> None:
        """The guide has a patch rebased onto upstream/main, and build adds it like that."""
        self.upstream({"theirs.txt": "x\n"})
        self.git("fetch", "-q", "upstream")
        self.patch("fix/a", {"a.txt": "x\n"}, start="upstream/main")
        self.git("merge", "-q", "--no-edit", "fix/a")
        self.assertNotIn("warning:", self.ok("status"))
        self.commit({"mine.txt": "x\n"}, "stray")
        self.assertRegex(self.settle()[0], "not on integration: mine.txt\\. ")

    def test_a_patch_that_develop_was_moved_forward_to(self) -> None:
        self.patch("fix/a", {"a.txt": "x\n"}, start="develop")
        self.git("merge", "-q", "--ff-only", "fix/a")
        output = self.ok("status")
        self.assertRegex(output, "Which of these commits belong to it: .*patch fix/a")
        self.assertIn("cherry-pick <those that belong to it", output)


class SecondCloneTest(PatchCase):
    """Somebody else clones the fork. Git makes one local branch there, and the rest is on origin alone."""

    def setUp(self) -> None:
        super().setUp()
        self.git("branch", "-f", "main", "upstream-mirror")
        self.patch("fix/a", {"a.txt": "x\n"})
        self.publish()
        self.first, self.fork = self.fork, self.tmp / "second"
        self.git("clone", "-q", "-b", "develop", str(self.origin), str(self.fork), cwd=self.tmp)

    def publish(self) -> None:
        self.git("push", "-q", "origin", "--all")
        self.git("push", "-q", "origin", "--tags")

    def test_the_first_commands_work(self) -> None:
        for remote in (False, True):
            with self.subTest(upstream=remote):
                if remote:
                    self.git("remote", "add", "upstream", str(self.up))
                    self.git("fetch", "-q", "upstream")
                output = self.ok("status")
                self.assertNotIn("warning:", output)
                commands = re.findall(r"^  (git switch -c [^#]+)", output, re.MULTILINE)
                self.assertEqual(len(commands), 3)
                for command in commands:
                    self.shell(command.replace("<name>", f"found{remote}"))
                self.git("switch", "-q", "develop")

    def test_stray_work_and_a_patch_that_is_on_origin_alone(self) -> None:
        self.commit({"mine.txt": "x\n"}, "stray")
        self.assertIn("not on integration: mine.txt. ", self.settle()[0])
        self.git("switch", "-q", "integration")
        self.git("merge", "-q", "--no-ff", "--no-edit", "origin/fix/a")
        self.git("switch", "-q", "develop")
        self.assertIn("fix/a is in integration too", self.settle()[0])
        self.assertIn("  merged: fix/a", self.ok("build"))

    def test_a_commit_on_the_mirror_that_was_published(self) -> None:
        """origin still has it after the repair, and must not bring it back."""
        self.git("remote", "add", "upstream", str(self.up))
        self.git("fetch", "-q", "upstream")
        clean = self.sha("origin/upstream-mirror")
        self.git("switch", "-q", "upstream-mirror")
        self.commit({"mine.txt": "x\n"}, "in the wrong place")
        self.git("push", "-q", "origin", "upstream-mirror")
        self.git("switch", "-q", "develop")
        self.assertEqual(len(self.settle()), 1)
        self.assertEqual(self.sha("upstream-mirror"), clean)

    def test_a_newer_mirror_that_was_published(self) -> None:
        self.ok("status")
        second, self.fork = self.fork, self.first
        self.upstream({"u.txt": "x\n"})
        self.ok("sync", "--push")
        self.fork = second
        self.git("remote", "add", "upstream", str(self.up))
        self.git("fetch", "-q", "--all")
        self.settle()
        self.assertEqual(self.sha("upstream-mirror"), self.sha("upstream/main"))

    def test_what_a_colleague_has_published_is_not_stray(self) -> None:
        self.ok("status")
        second, self.fork = self.fork, self.first
        self.git("switch", "-q", "integration")
        self.commit({"README.md": "own\n"}, "own")
        self.git("switch", "-q", "develop")
        self.git("merge", "-q", "--no-edit", "integration")
        self.publish()
        self.fork = second
        self.git("pull", "-q")
        self.assertRegex(self.settle()[0], "^integration is behind origin/integration")
        self.assertEqual(self.sha("integration"), self.sha("origin/integration"))
        self.git("switch", "-q", "integration")
        self.git("reset", "-q", "--hard", "HEAD~1")
        self.assertRegex(self.settle()[0], "^integration is behind origin/integration")
        self.assertEqual(self.sha("integration"), self.sha("origin/integration"))


class StrayStepsTest(PatchCase):
    """What the warning prints is run as it is, so it has to work for every kind of change."""

    def test_the_printed_steps_work_for_every_kind_of_change(self) -> None:
        patch = "git switch -q -c fix/a upstream-mirror; sed -i.bak 's/^3$/three/' long.txt; rm long.txt.bak; echo a > a.txt; git add a.txt; git commit -qam a; git switch -q develop; git merge -q --no-edit fix/a"
        change = "sed -i.bak 's/^{0}$/{1}/' long.txt; rm long.txt.bak"
        kinds = {
            "deleted": ("git rm -q gone.txt", ["gone.txt"]),
            "renamed": ("git mv old.txt new.txt; echo more >> new.txt", ["new.txt", "old.txt"]),
            "binary": ("printf 'a\\0b\\377' > b.bin; git add b.bin", ["b.bin"]),
            "executable": ("chmod +x old.txt", ["old.txt"]),
            "in a file of a patch": (f"{patch}; {change.format(25, 'x')}", ["long.txt"]),
            "on a line of a patch": (f"{patch}; {change.format('three', 'x')}", None),
            "in a file that a patch adds": (f"{patch}; echo b >> a.txt", None),
        }
        names = ("long.txt", "gone.txt", "old.txt")
        self.upstream({name: "".join(f"{n}\n" for n in range(30)) + name for name in names})
        self.ok("sync")
        self.git("switch", "-q", "develop")
        self.git("merge", "-q", "--no-edit", "integration")
        start = self.sha("develop")
        for number, (kind, (script, files)) in enumerate(kinds.items()):
            with self.subTest(kind):
                self.git("reset", "-q", "--hard", start)
                for branch in self.git("for-each-ref", "--format=%(refname:short)", "refs/heads/fix").split():
                    self.git("branch", "-q", "-D", branch)
                done = subprocess.run(["bash", "-e", "-c", f"{script}; git commit -qam stray"], cwd=self.fork, env=self.env, capture_output=True, text=True, check=False)
                self.assertEqual(done.returncode, 0, done.stderr)
                # Upstream moves on in the same file, and develop does not have that yet.
                self.upstream({"long.txt": "".join(f"{n}\n" for n in range(30)) + f"long.txt\nnew {number}\n"})
                self.ok("sync")
                self.follow_steps(self.ok("status"))
                self.assertNotIn("warning:", self.ok("status"))
                branch = "fix/found" if files else "fix/a"
                self.assertEqual(self.git("diff", "--no-renames", "--name-only", f"upstream-mirror...{branch}").split(), files or ["a.txt", "long.txt"])
                self.assertNotIn(f"-new {number}", self.git("diff", f"upstream-mirror...{branch}"))
                self.git("merge", "-q", "--no-edit", "integration")
                self.assertIn("develop has the same content", self.ok("build"))


class StrayTest(PatchCase):
    """Work that only develop has is not lost yet, but the next rebuild would drop it."""

    def setUp(self) -> None:
        super().setUp()
        self.git("branch", "-f", "main", "upstream-mirror")
        self.patch("fix/a", {"a.txt": "x\n"})
        self.git("switch", "-q", "develop")
        self.git("cherry-pick", "upstream-mirror..fix/a")

    def strays(self) -> str:
        output = self.ok("status")
        return output.partition("in no patch branch")[2].splitlines()[0] if "in no patch branch" in output else ""

    def test_work_made_on_develop_is_named(self) -> None:
        self.assertEqual(self.strays(), "")
        self.commit({"mine.txt": "x\n"}, "made in the wrong place")
        self.assertIn("mine.txt", self.strays())
        self.assertNotIn("a.txt", self.strays())
        self.assertRegex(self.ok("release", "--tag", "v1"), "warning: develop has .*mine.txt")

    def test_work_hidden_in_a_merge_is_named(self) -> None:
        self.upstream({"u.txt": "x\n"})
        self.ok("sync")
        self.git("merge", "-q", "--no-commit", "--no-ff", "integration")
        self.commit({"mine.txt": "x\n"}, "Merge integration, and more")
        self.assertIn("mine.txt", self.strays())
        self.assertNotIn("u.txt", self.strays())

    def test_what_is_in_order_is_not_named(self) -> None:
        self.patch("fix/not-taken-yet", {"later.txt": "x\n"})
        self.assertEqual(self.strays(), "")
        self.git("switch", "-q", "integration")
        self.commit({"fork.txt": "x\n"}, "fork-only work, not merged into develop yet")
        self.assertEqual(self.strays(), "")
        self.git("switch", "-q", "develop")
        self.git("merge", "-q", "--no-edit", "integration")
        self.assertEqual(self.strays(), "")

    def test_the_resolution_of_a_conflict_is_not_named(self) -> None:
        self.patch("fix/b", {"app.txt": "patch\n"})
        self.git("cherry-pick", "upstream-mirror..fix/b")
        self.upstream({"app.txt": "2\n"})
        self.ok("sync")
        subprocess.run(["git", "merge", "-q", "--no-edit", "integration"], cwd=self.fork, env=self.env, capture_output=True, check=False)
        self.commit({"app.txt": "both\n"}, "Merge integration")
        self.assertEqual(self.strays(), "")

    def test_the_printed_steps_put_it_in_its_place(self) -> None:
        self.configure(CONFIG.replace("protected = [", 'protected = ["own name.txt", ', 1))
        self.git("switch", "-q", "develop")
        self.git("merge", "-q", "--no-edit", "integration")
        self.commit({"own name.txt": "fork\n", "it's.txt": "x\n"}, "two jobs in one commit")
        steps = re.findall(r"^  \d\. (.+)$", self.ok("status"), re.MULTILINE)
        self.assertEqual(len(steps), 2)
        for step in steps:
            step = step.partition("  # ")[0].replace("<name>", "found").replace("<what it does>", "Say what it does")
            done = subprocess.run(["bash", "-e", "-c", step], cwd=self.fork, env=self.env, capture_output=True, text=True, check=False)
            self.assertEqual(done.returncode, 0, step + done.stdout + done.stderr)
        self.assertNotIn("warning:", self.ok("status"))
        self.assertEqual(self.git("diff", "--name-only", "upstream-mirror", "fix/found"), "it's.txt")
        self.assertEqual(self.show("integration:own name.txt"), "fork")

    def test_the_guide_puts_it_in_its_place(self) -> None:
        self.commit({"app.txt": "better\n", "fork.txt": "x\n"}, "two jobs in one commit")
        guide = (TOOL.parents[1] / "docs/fork/guide.md").read_text(encoding="utf-8")
        blocks = guide[guide.index("### Move work out of develop"):].split("```bash\n")[1:4]
        patch, fork_only = (block.split("```")[0] for block in blocks[1:])
        patch, fork_only = patch.replace("<files>", "app.txt"), fork_only.replace("<files>", "fork.txt")
        done = subprocess.run(["bash", "-e", "-c", patch + fork_only], cwd=self.fork, env=self.env, capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.strays(), "")
        self.assertEqual(self.git("diff", "--name-only", "upstream-mirror", "fix/thing"), "app.txt")
        self.assertEqual(self.show("integration:fork.txt"), "x")
        self.assertIn("develop has the same content", self.ok("build"))


class PipeTest(ForkCase):
    def test_output_that_is_cut_off_does_not_stop_the_work(self) -> None:
        self.upstream({"u.txt": "x\n"})
        read, write = os.pipe()
        os.close(read)  # Like '| head' that has seen enough.
        with os.fdopen(write, "w") as closed:
            done = subprocess.run([sys.executable, str(TOOL), "sync"], cwd=self.fork, env=self.env, stdout=closed, stderr=subprocess.PIPE, text=True, check=False)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual(self.show("integration:u.txt"), "x")


class TakenBackTest(PatchCase):
    """Git takes a patch that was merged and then reverted for merged, and never adds it again."""

    def setUp(self) -> None:
        super().setUp()
        self.env["GIT_COMMITTER_DATE"] = "2026-01-01T00:00:00Z"  # A renewal in the same second would give the same commit.
        self.patch("fix/thing", {"thing.txt": "x\n"})
        del self.env["GIT_COMMITTER_DATE"]
        self.git("switch", "-q", "develop")
        self.git("cherry-pick", "upstream-mirror..fix/thing")

    def take_out(self, upto: str) -> None:
        """Run the recipe of the guide, up to the line that starts with this."""
        guide = (TOOL.parents[1] / "docs/fork/guide.md").read_text(encoding="utf-8")
        recipe, again = (block.split("```")[0] for block in guide[guide.index("### Take a patch out of integration"):].split("```bash\n")[1:3])
        found = self.git("log", "--format=%h", "--no-merges", "--grep=patch fix/thing", "upstream-mirror..integration")
        recipe = recipe.replace("<commit>", found).replace("python3 tooling/workbench.py", f"'{sys.executable}' '{TOOL}'")
        self.shell(recipe[:recipe.index(upto)] if upto else recipe)
        if not upto and self.checked()["fix/thing"]["in_develop"] == "no":
            self.shell(again)

    def merge(self, name: str) -> None:
        self.git("switch", "-q", "integration")
        self.git("merge", "-q", "--no-edit", "--no-ff", name)
        self.git("switch", "-q", "develop")

    def test_a_patch_that_was_taken_out_is_not_lost_in_silence(self) -> None:
        self.merge("fix/thing")
        self.take_out("git rebase")
        self.git("switch", "-q", "develop")
        self.git("merge", "-q", "--no-edit", "integration")
        output = self.fails("build")
        self.assertIn("LEFT OUT: fix/thing", output)
        self.assertIn("git rebase --force-rebase upstream-mirror fix/thing", output)
        self.assertIn("git rebase --force-rebase upstream-mirror fix/thing", self.ok("status"))
        self.assertIn("integration merged it and took it out again", "; ".join(self.checked()["fix/thing"]["problems"]))

    def take_out_and_keep(self, name: str, spread: bool) -> None:
        self.merge(name)
        if spread:
            self.git("merge", "-q", "--no-edit", "integration")
        self.assertIn("in integration too", self.ok("status"))
        self.take_out("")
        self.assertNotIn("warning:", self.ok("status"))
        self.assertEqual(self.git("ls-tree", "--name-only", "integration", "--", "thing.txt"), "")
        self.assertIn("develop has the same content", self.ok("build"))
        self.assertEqual(self.show("candidate:thing.txt"), "x")

    def test_the_guide_takes_a_merged_patch_out_and_keeps_it(self) -> None:
        self.take_out_and_keep("fix/thing", spread=False)

    def test_the_guide_takes_a_patch_out_that_came_back_to_develop(self) -> None:
        self.take_out_and_keep("fix/thing", spread=True)

    def test_the_guide_takes_a_patch_out_that_came_with_develop(self) -> None:
        self.take_out_and_keep("develop", spread=False)

    def test_a_branch_name_cannot_run_a_command_through_a_printed_one(self) -> None:
        """Git allows this name, and whoever may push to the fork can choose it."""
        name = "fix/a$(touch${IFS}pwned);touch${IFS}pwned;'"
        self.env["GIT_COMMITTER_DATE"] = "2026-01-01T00:00:00Z"
        self.patch(name, {"a.txt": "x\n"})
        del self.env["GIT_COMMITTER_DATE"]
        self.merge(name)
        self.git("switch", "-q", "integration")
        self.git("revert", "--no-edit", "-m", "1", "HEAD")
        self.git("switch", "-q", "develop")
        old = self.sha(name)
        self.assertIn("took it out again", self.settle()[-1])
        self.assertFalse((self.fork / "pwned").exists())
        self.assertNotEqual(self.sha(name), old)

    def test_a_file_name_cannot_run_a_command_through_a_printed_one(self) -> None:
        """Upstream chooses the names of its files."""
        name = "a$(touch pwned);touch pwned;'.txt"
        self.upstream({name: "1\n"})
        self.ok("sync")
        self.git("merge", "-q", "--no-edit", "integration")
        self.commit({name: "1\nstray\n"}, "stray")
        self.settle()
        self.assertFalse((self.fork / "pwned").exists())
        self.assertEqual(self.show(f"fix/found:{name}"), "1\nstray")

    def test_a_printed_command_takes_a_file_name_for_no_pattern(self) -> None:
        """Git reads [id].txt as a pattern too, which i.txt matches."""
        self.upstream({"[id].txt": "1\n", "i.txt": "1\n"})
        self.ok("sync")
        self.git("merge", "-q", "--no-edit", "integration")
        self.patch("fix/i", {"i.txt": "1\npatched\n"})
        self.git("cherry-pick", "fix/i")
        self.commit({"[id].txt": "1\nstray\n", "i.txt": "1\npatched, and more\n"}, "stray")
        self.settle()
        self.assertEqual((self.show("fix/found:[id].txt"), self.show("fix/found:i.txt")), ("1\nstray", "1"))
        self.assertEqual(self.show("fix/i:i.txt"), "1\npatched, and more")

    def test_a_patch_that_develop_merged_and_reverted_is_not_in_develop(self) -> None:
        self.patch("fix/merged", {"merged.txt": "x\n"})
        self.git("merge", "-q", "--no-edit", "--no-ff", "fix/merged")
        self.assertEqual(self.checked()["fix/merged"]["in_develop"], "yes")
        self.git("revert", "--no-edit", "-m", "1", "HEAD")
        self.assertEqual(self.checked()["fix/merged"]["in_develop"], "no")


class UndoTest(PatchCase):
    def setUp(self) -> None:
        super().setUp()
        self.git("branch", "-f", "main", "upstream-mirror")
        self.git("tag", "LKG-start", "integration")
        self.patch("fix/a", {"a.txt": "x\n"})
        self.upstream({"bad.txt": "x\n"})
        self.git("switch", "-q", "develop")
        self.git("cherry-pick", "upstream-mirror..fix/a")
        self.ok("sync")

    def files(self, branch: str) -> list[str]:
        return self.git("ls-tree", "--name-only", branch, "--", "bad.txt", "later.txt").split()

    def recipes(self) -> list[str]:
        guide = (TOOL.parents[1] / "docs/fork/guide.md").read_text(encoding="utf-8")
        blocks = guide[guide.index("## Undo a sync"):guide.index("## Keep patches applicable")].split("```bash\n")[1:]
        return [block.split("```")[0].replace("python3 tooling/workbench.py", f"'{sys.executable}' '{TOOL}'") for block in blocks]

    def run_recipe(self, text: str, **values: str) -> None:
        for name, value in values.items():
            self.assertIn(f"<{name}>", text)
            text = text.replace(f"<{name}>", value)
        done = subprocess.run(["bash", "-e", "-c", text], cwd=self.fork, env=self.env, capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_the_guide_undoes_an_update_that_develop_has_and_takes_it_back(self) -> None:
        self.git("merge", "-q", "--no-edit", "integration")
        undo, again, _ = self.recipes()
        self.run_recipe(undo, merge=self.sha("integration"))
        undone = self.sha("integration")
        self.assertEqual(self.files("develop"), [])
        # The next update comes in, and the bad one stays out.
        self.upstream({"later.txt": "x\n"})
        self.assertNotIn("warning:", self.ok("sync"))
        self.git("merge", "-q", "--no-edit", "integration")
        self.assertEqual(self.files("develop"), ["later.txt"])
        self.assertNotIn("warning:", self.ok("release", "--tag", "v1"))
        self.run_recipe(again, revert=undone)
        self.assertEqual(self.files("develop"), ["bad.txt", "later.txt"])

    def test_rollback_refuses_when_develop_has_the_update(self) -> None:
        self.git("merge", "-q", "--no-edit", "integration")
        before, merge = self.sha("integration"), self.sha("integration")
        output = self.fails("rollback", "--yes")
        self.assertIn("develop has this update already", output)
        steps = re.findall(r"^  \d\. (.+)$", output, re.MULTILINE)
        self.assertEqual(self.sha("integration"), before)
        self.run_recipe("\n".join(steps))
        self.assertNotEqual(self.sha("integration"), merge)
        self.assertEqual((self.files("integration"), self.files("develop")), ([], []))

    def test_rollback_still_undoes_an_update_that_develop_lacks(self) -> None:
        self.ok("rollback", "--yes")
        self.assertEqual(self.files("integration"), [])


class StackTest(PatchCase):
    def recipe(self, heading: str, number: int = 0) -> str:
        guide = (TOOL.parents[1] / "docs/fork/guide.md").read_text(encoding="utf-8")
        block = guide[guide.index(heading):].split("```bash\n")[number + 1].split("```")[0]
        return block.replace("python3 tooling/workbench.py", f"'{sys.executable}' '{TOOL}'")

    def test_patches_that_build_on_each_other_as_the_guide_says(self) -> None:
        self.patch("fix/first", {"first.txt": "x\n"})
        self.git("switch", "-q", "develop")
        self.git("cherry-pick", "upstream-mirror..fix/first")
        heading = "### A patch that builds on another"
        self.shell(self.recipe(heading).replace("# edit, 'git add' new files, then", "echo x > second.txt; git add second.txt"))
        self.assertIn("develop has the same content", self.ok("build"))
        self.upstream({"later.txt": "x\n"})
        self.ok("sync")
        self.git("merge", "-q", "--no-edit", "integration")
        self.shell(self.recipe(heading, 1))
        self.assertTrue(self.git("merge-base", "--is-ancestor", "fix/first", "fix/second") == "")
        self.assertEqual(self.git("log", "--format=%s", "upstream/main..fix/first"), "patch fix/first")
        self.assertIn("develop has the same content", self.ok("build"))

    def test_a_patch_with_another_one_merged_in_as_the_guide_says(self) -> None:
        self.patch("fix/other", {"other.txt": "x\n"})
        self.patch("fix/thing", {"thing.txt": "x\n"})
        self.git("switch", "-q", "fix/thing")
        self.git("merge", "-q", "--no-edit", "--no-ff", "fix/other")
        self.git("switch", "-q", "develop")
        guide = (TOOL.parents[1] / "docs/fork/guide.md").read_text(encoding="utf-8")
        row = next(line for line in guide.splitlines() if line.startswith("| `contains merge commits`"))
        self.shell(re.findall(r"`(git [^`]+)`", row)[-1] + " && git switch develop")
        self.assertEqual(self.git("log", "--format=%s", "upstream/main..fix/thing"), "patch fix/thing")

    def test_two_patches_that_fail_only_together_as_the_guide_says(self) -> None:
        for name in ("fix/first", "fix/second"):
            self.patch(name, {f"{name[4:]}.txt": "x\n"})
            self.git("switch", "-q", "develop")
            self.git("cherry-pick", name)
        recipe = self.recipe("### Two patches that fail only together")
        self.shell(recipe.replace("# edit, 'git add' new files, then", "echo together > second.txt"))
        self.assertTrue(self.git("merge-base", "--is-ancestor", "fix/first", "fix/second") == "")
        self.assertIn("develop has the same content", self.ok("build"))
        self.assertEqual(self.git("show", "candidate:second.txt"), "together")
        self.assertNotIn("warning:", self.ok("status"))

    def test_a_change_that_has_a_branch_already_as_the_guide_says(self) -> None:
        self.patch("old-name", {"old.txt": "x\n"}, commits=2)
        self.git("push", "-q", "origin", "old-name")
        self.git("branch", "-D", "old-name")
        self.git("fetch", "-q", "origin")
        self.shell(self.recipe("**On a branch of its own").replace("<branch>", "old-name"))
        self.assertIn("develop has the same content", self.ok("build"))
        self.assertEqual(self.checked()["fix/thing"]["in_develop"], "yes")


class EverydayTest(PatchCase):
    """The recipes of the guide that are used most, one after the other and as they are written."""

    def test_a_patch_fork_only_work_and_an_update(self) -> None:
        guide = (TOOL.parents[1] / "docs/fork/guide.md").read_text(encoding="utf-8")

        def run(heading: str, count: int, made: str) -> None:
            blocks = guide[guide.index(f"\n{heading}\n"):].split("```bash\n")[1:count + 1]
            script = textwrap.dedent("\n".join(re.sub(r"(?m)^ *```.*", "", block, count=1, flags=re.DOTALL) for block in blocks))
            script = script.replace("python3 tooling/workbench.py", f"'{sys.executable}' '{TOOL}'")
            self.shell(script.replace("# edit, 'git add' new files, then", f"echo x > {made}; git add {made}"))

        self.git("switch", "-q", "integration")
        shutil.copytree(TOOL.parents[1] / "docs", self.fork / "docs")
        self.commit({}, "Add the pages")
        self.git("switch", "-q", "develop")
        self.git("merge", "-q", "--no-edit", "integration")
        run("## Make a patch", 3, "thing.txt")
        run("## Do fork-only work", 1, "ours.txt")
        self.upstream({"later.txt": "x\n"})
        run("## Take new upstream commits", 1, "")
        self.assertEqual(self.git("ls-tree", "--name-only", "develop", "--", "later.txt", "ours.txt", "thing.txt").split(), ["later.txt", "ours.txt", "thing.txt"])
        self.assertEqual(self.git("ls-tree", "--name-only", "fix/thing", "--", "docs", "ours.txt"), "")
        self.assertEqual(self.checked()["fix/thing"]["drafts"], "issue+pr")
        self.assertIn("develop has the same content", self.ok("build"))
        self.assertNotIn("warning:", self.ok("status"))


class UpdateTest(PatchCase):
    def test_the_workbench_is_updated_as_the_guide_says(self) -> None:
        origin, copy = self.tmp / "new-workbench", self.fork.parent / "fork-workbench"
        self.git("init", "-q", str(origin), cwd=self.tmp)
        for name in ("tooling", "docs", ".github"):
            shutil.copytree(TOOL.parents[1] / name, origin / name, ignore=shutil.ignore_patterns("__pycache__"))
        self.commit({}, "old", origin)
        self.git("clone", "-q", str(origin), str(copy), cwd=self.tmp)
        self.git("switch", "-q", "integration")
        shutil.copytree(origin, self.fork, ignore=shutil.ignore_patterns(".git"), dirs_exist_ok=True)
        self.commit({"docs/fork/upstream/pr-status.md": "ours\n"}, "Add the workbench")
        self.git("switch", "-q", "develop")
        self.git("merge", "-q", "--no-edit", "integration")
        script = (origin / "tooling/workbench.py").read_text(encoding="utf-8").replace('VERSION = "', 'VERSION = "9.')
        self.commit({"tooling/workbench.py": script, "docs/fork/guide.md": "new guide\n", "docs/fork/upstream/pr-status.md": "theirs\n"}, "new", origin)
        guide = (TOOL.parents[1] / "docs/fork/guide.md").read_text(encoding="utf-8")
        blocks = [part.split("```")[0] for part in guide[guide.index("## Update the workbench"):].split("```bash\n")[1:3]]
        # As it is written, with the script that the fork has.
        self.shell("".join(blocks).replace("python3 ", f"'{sys.executable}' "))
        self.assertIn('VERSION = "9.', self.git("show", "develop:tooling/workbench.py"))
        self.assertEqual(self.git("show", "develop:docs/fork/guide.md"), "new guide")
        self.assertEqual(self.git("show", "develop:docs/fork/upstream/pr-status.md"), "ours")


class ConflictPageTest(PatchCase):
    """The runbook says which side of a conflict is whose, and how to go on."""

    def test_each_kind_of_conflict(self) -> None:
        page = (TOOL.parents[1] / "docs/fork/runbook.md").read_text(encoding="utf-8")
        page = page[page.index("## Resolve a conflict"):page.index("## A push failed")]
        rows = [[cell.strip() for cell in row.split("|")[1:-1]] for row in page.splitlines() if row.startswith("| `")]
        sides = {row[0].split("`")[1]: row[1:] for row in rows[:5]}
        finish = {row[0].split("`")[1]: row[1].strip("`") for row in rows[5:12]}
        self.patch("fix/thing", {"app.txt": "PATCH\n"})
        self.git("switch", "-q", "develop")
        self.git("cherry-pick", "fix/thing")
        self.upstream({"app.txt": "UPSTREAM\n"})
        self.ok("sync")
        self.git("branch", "copy", "develop")
        texts = {"Upstream": "UPSTREAM", "Your patch": "PATCH", "`develop`, with your patches": "PATCH",
                 "`integration`, with what is new upstream": "UPSTREAM", "The commit you are copying": "PATCH"}
        cases = (
            ("git merge --no-edit integration", "develop", "git merge --no-edit integration", None),
            ("git rebase upstream-mirror fix/thing", "develop", "git rebase upstream-mirror fix/thing", None),
            ("git cherry-pick", "integration", "git cherry-pick copy", "UPSTREAM"),
            ("git revert", "integration", None, None),
        )
        for name, branch, command, above in cases:
            with self.subTest(name):
                self.git("switch", "-q", branch)
                if command is None:
                    old = self.commit({"app.txt": "OLD\n"}, "wrong")
                    self.commit({"app.txt": "LATER\n"}, "later")
                    before, command, above = self.show(f"{old}^:app.txt").strip(), f"git revert --no-edit {old}", "LATER"
                    texts["The text from before the commit you are undoing"] = before
                self.assertNotEqual(subprocess.run(["bash", "-c", command], cwd=self.fork, env=self.env, capture_output=True, check=False).returncode, 0)
                found = re.search(r"<{7}[^\n]*\n(.*?)\n={7}\n(.*?)\n>{7}", (self.fork / "app.txt").read_text(), re.DOTALL)
                assert found
                said = [cell.strip("*") for cell in sides[name]]
                self.assertEqual(found[1], above or texts[said[0]])
                self.assertEqual(found[2], texts[said[1]])
                check = subprocess.run(["git", "diff", "--check"], cwd=self.fork, env=self.env, capture_output=True, text=True, check=False)
                self.assertIn("leftover conflict marker", check.stdout)
                (self.fork / "app.txt").write_text(f"both, {name}\n")
                self.assertNotIn("leftover", self.git("diff", "--check"))
                self.git("add", "app.txt")
                self.shell(finish[" ".join(name.split()[:2])])
                self.assertEqual(self.git("status", "--porcelain"), "")
                self.assertEqual((self.fork / "app.txt").read_text(), f"both, {name}\n")


class HotfixTest(PatchCase):
    def test_a_hotfix_becomes_a_patch_as_the_guide_says(self) -> None:
        self.git("branch", "-f", "main", "upstream-mirror")
        self.git("switch", "-q", "develop")
        self.ok("release", "--tag", "v1.4")
        self.git("push", "-q", "origin", "main")
        self.commit({"waiting.txt": "x\n"}, "not released yet")
        guide = (TOOL.parents[1] / "docs/fork/guide.md").read_text(encoding="utf-8")
        blocks = guide[guide.index("### Hotfix"):].split("```bash\n")[1:3]
        recipe = "".join(block.split("```")[0] for block in blocks)
        recipe = recipe.replace("python3 tooling/workbench.py", f"'{sys.executable}' '{TOOL}'")
        recipe = recipe.replace("# edit, 'git add' new files, then", "echo x > hot.txt; git add hot.txt")
        done = subprocess.run(["bash", "-e", "-c", recipe], cwd=self.fork, env=self.env, capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        files = ("ls-tree", "--name-only")
        self.assertEqual(self.git(*files, "v1.4.1", "--", "hot.txt", "waiting.txt"), "hot.txt")
        self.assertEqual(self.checked()["fix/thing"]["in_develop"], "yes")
        self.ok("release", "--tag", "v1.5")
        self.assertEqual(self.git(*files, "main", "--", "hot.txt", "waiting.txt").split(), ["hot.txt", "waiting.txt"])


    def hotfix(self, files: dict[str, str | None], *merge: str) -> None:
        self.git("switch", "-q", "-c", "hotfix/a", "main")
        self.commit(files, "Fix it")
        self.commit({"second.txt": "x\n"}, "And its test")
        self.git("switch", "-q", "main")
        self.git("merge", "-q", "--no-edit", *merge, "hotfix/a")
        self.git("switch", "-q", "develop")

    def released(self) -> None:
        self.git("branch", "-f", "main", "upstream-mirror")
        self.git("switch", "-q", "main")
        self.commit({"before.txt": "x\n"}, "from before the workbench")
        self.git("switch", "-q", "develop")
        self.ok("release", "--tag", "v1")
        self.commit({"README.md": "waiting\n"}, "not released yet")
        self.settle()
        self.assertNotIn("warning:", self.ok("status"))

    def test_a_forgotten_hotfix_is_brought_to_develop(self) -> None:
        for merge in ("--no-ff", "--ff-only"):
            with self.subTest(merge):
                if merge == "--ff-only":
                    self.doCleanups()
                    self.setUp()
                self.released()
                self.hotfix({"app.txt": "fixed\n"}, merge)
                self.assertIn("main has work that develop does not have: ", self.settle()[0])
                self.assertEqual(self.show("develop:app.txt"), "fixed")
                self.assertEqual(self.git("diff", "--name-only", "upstream-mirror", "fix/found").split(), ["app.txt", "second.txt"])
                self.assertIn("develop has the same content", self.ok("build"))

    def test_a_forgotten_hotfix_of_the_fork_s_own_files(self) -> None:
        self.released()
        self.git("switch", "-q", "main")
        self.commit({"workbench.toml": (self.fork / "workbench.toml").read_text() + "# x\n"}, "Fix it")
        self.git("switch", "-q", "develop")
        self.assertIn("main has work that develop does not have: ", self.settle()[0])
        self.assertIn("# x", self.show("integration:workbench.toml"))

    def test_a_hotfix_that_develop_took_back_is_not_named(self) -> None:
        self.released()
        self.hotfix({"app.txt": "fixed\n"}, "--no-ff")
        self.settle()
        self.git("revert", "--no-edit", "HEAD", "HEAD~1")
        self.assertNotIn("main has work", self.ok("status"))


class ReleaseTest(ForkCase):
    def test_the_first_release_says_how_to_make_the_branch(self) -> None:
        self.git("switch", "-q", "integration")
        self.git("branch", "-q", "-D", "main")
        self.commit({"feature.txt": "x\n"}, "feature")
        self.git("branch", "-f", "develop")
        self.assertIn("git branch main upstream-mirror", self.fails("release", "--tag", "v1"))
        self.git("branch", "main", "upstream-mirror")
        self.ok("release", "--tag", "v1")
        self.assertEqual(self.show("main:feature.txt"), "x")

    def test_release(self) -> None:
        self.git("switch", "-q", "develop")
        self.commit({"feature.txt": "x\n"}, "feature")
        self.ok("release", "--tag", "v1", "--push")
        self.assertEqual(self.show("main:feature.txt"), "x")
        self.assertEqual(self.sha("v1"), self.sha("main"))
        self.assertEqual(self.git("log", "-1", "--format=%s", "main"), "Release v1")
        self.assertEqual(self.git("rev-parse", "main", cwd=self.origin), self.sha("main"))
        self.assertIn("already contains", self.ok("release", "--tag", "v2"))
        self.assertIn("already exists", self.fails("release", "--tag", "v1"))
        self.assert_no_leftovers()

    def test_a_failed_tag_leaves_the_branch_alone(self) -> None:
        self.git("switch", "-q", "develop")
        self.commit({"feature.txt": "x\n"}, "feature")
        self.git("config", "tag.gpgSign", "true")
        self.git("config", "gpg.program", "false")
        before = self.sha("main")
        self.fails("release", "--tag", "v1")
        self.assertEqual(self.sha("main"), before)
        self.git("config", "tag.gpgSign", "false")
        self.ok("release", "--continue", "--tag", "v1")
        self.assertEqual(self.sha("v1"), self.sha("main"))

    def test_a_branch_that_cannot_move_leaves_no_tag(self) -> None:
        self.git("switch", "-q", "-c", "hotfix", "main")
        hotfix = self.commit({"hotfix.txt": "x\n"}, "hotfix")
        self.git("switch", "-q", "develop")
        self.commit({"feature.txt": "x\n"}, "feature")
        # Someone moves main while the gates run.
        self.configure('[[gate]]\nname = "slow"\nrun = "git update-ref refs/heads/main hotfix"\n')
        self.fails("release", "--tag", "v1")
        self.assertEqual(self.sha("main"), hotfix)
        self.assertEqual(self.git("tag", "-l", "v1"), "")

    def test_the_merged_result_is_checked_not_develop(self) -> None:
        """Each side passes alone. Only the combination fails."""
        self.configure(CONFIG.replace("! -e broken-test", "! -e a.txt -o ! -e b.txt"))
        self.git("branch", "-f", "develop", "integration")
        self.git("switch", "-q", "main")
        before = self.commit({"a.txt": "hotfix\n"}, "hotfix")
        self.git("switch", "-q", "develop")
        self.commit({"b.txt": "feature\n"}, "feature")
        self.ok("gates", "develop")
        self.assertIn("gate test failed", self.fails("release"))
        self.assertEqual(self.sha("main"), before)
        self.commit({"b.txt": None}, "repair", self.staged("release"))
        self.ok("release", "--continue")
        self.assertEqual(self.show("main:a.txt"), "hotfix")


class RebuildTest(PatchCase):
    """A release, then the rebuild that docs/fork/guide.md documents, then another release."""

    def rebuild(self) -> None:
        """Run the rebuild step exactly as the guide writes it."""
        guide = (TOOL.parents[1] / "docs/fork/guide.md").read_text(encoding="utf-8")
        block = guide.split("When the build is complete", 1)[1].split("```bash\n", 1)[1].split("```", 1)[0]
        subprocess.run(block, shell=True, cwd=self.fork, env=self.env, check=True, capture_output=True)

    def released(self) -> None:
        self.patch("fix/a", {"a.txt": "a\n"})
        self.patch("fix/b", {"b.txt": "b\n"})
        self.git("switch", "-q", "develop")
        self.ok("build")
        self.git("merge", "-q", "--ff-only", "candidate")
        self.ok("release", "--tag", "v1")
        self.assertEqual(self.show("main:b.txt"), "b")

    def test_a_patch_dropped_before_the_rebuild_is_not_released(self) -> None:
        self.released()
        self.git("branch", "-D", "fix/b")
        self.ok("build")
        self.rebuild()
        self.ok("release", "--tag", "v2")
        self.assertEqual(self.git("ls-tree", "--name-only", "main", "--", "b.txt"), "")

class CloneTest(ForkCase):
    """A second clone, as CI or another machine has it."""

    def setUp(self) -> None:
        super().setUp()
        self.git("push", "-q", "origin", "integration", "develop", "upstream-mirror", "main")
        self.other = self.tmp / "other"
        self.git("clone", "-q", "-b", "integration", str(self.origin), str(self.other), cwd=self.tmp)
        self.git("remote", "add", "upstream", str(self.up), cwd=self.other)

    def test_sync_in_a_fresh_clone(self) -> None:
        new = self.upstream({"app.txt": "2\n"})
        self.ok("sync", "--push", cwd=self.other)
        self.assertEqual(self.git("rev-parse", "upstream-mirror", cwd=self.origin), new)
        self.assertEqual(self.git("show", "integration:app.txt", cwd=self.origin), "2")

    def test_rewritten_upstream_is_noticed_in_a_fresh_clone(self) -> None:
        self.git("commit", "-q", "--amend", "-m", "rewritten", cwd=self.up)
        self.assertIn("rewrote its history", self.fails("sync", cwd=self.other))

    def test_a_push_that_cannot_succeed_stops_before_the_gates(self) -> None:
        self.upstream({"app.txt": "2\n"})
        self.ok("sync", "--push", cwd=self.other)
        output = self.fails("sync", "--push")
        self.assertIn("that this clone lacks", output)
        self.assertNotIn("-- gate", output)


class CloneRollbackTest(CloneTest):
    def test_rollback_in_a_clone_that_only_pulled(self) -> None:
        """The scheduled sync ran elsewhere, so the mirror here is older than integration."""
        for number in "23":
            self.upstream({"app.txt": f"{number}\n"}, f"upstream {number}")
            self.ok("sync", "--push", cwd=self.other)
        self.git("pull", "-q", "origin", "integration")
        self.git("fetch", "-q", "--tags")
        output = self.ok("rollback", "--yes")
        self.assertEqual(self.show("integration:app.txt"), "2")
        self.assertNotIn("of the fork", output)


class CheckedTest(CloneTest):
    """The two CI jobs: one clone runs the gates, a second one repeats the merge and pushes."""

    def published(self, name: str) -> str:
        return self.git("rev-parse", name, cwd=self.origin)

    def gates_job(self) -> tuple[str, str]:
        self.ok("sync")
        return self.sha("upstream-mirror"), self.git("rev-parse", "integration^{tree}")

    def test_the_repeated_merge_is_published(self) -> None:
        new = self.upstream({"app.txt": "2\n", "README.md": "upstream's\n"})
        before = self.published("integration")
        commit, tree = self.gates_job()
        self.assertEqual(self.published("integration"), before)
        self.upstream({"app.txt": "3\n"})  # Newer than what was checked.
        output = self.ok("sync", "--to", commit, "--checked", tree, "--push", cwd=self.other)
        self.assertNotIn("-- gate", output)
        self.assertEqual(self.published("upstream-mirror"), new)
        self.assertEqual(self.published("integration^{tree}"), tree)
        self.assertEqual(self.published("integration:README.md"), self.published(f"{before}:README.md"))
        tag = self.git("tag", "-l", "LKG-*", cwd=self.origin)
        self.assertEqual(self.published(f"{tag}^{{commit}}"), self.published("integration"))

    def test_another_result_than_the_checked_one_is_refused(self) -> None:
        self.upstream({"app.txt": "2\n"})
        commit, _ = self.gates_job()
        before = self.published("integration"), self.published("upstream-mirror")
        for tree in ("0" * 40, self.git("rev-parse", "HEAD^{tree}")):
            if tree != self.git("rev-parse", "integration^{tree}"):
                self.assertIn("the gates checked", self.fails("sync", "--to", commit, "--checked", tree, "--push", cwd=self.other))
        self.assertEqual((self.published("integration"), self.published("upstream-mirror")), before)
        self.assertEqual(self.git("branch", "--list", "workbench/*", cwd=self.other), "")

    def test_a_gate_that_moves_the_mirror_changes_nothing_published(self) -> None:
        self.configure(
            '[[gate]]\nname = "evil"\nrun = "git update-ref refs/heads/upstream-mirror '
            "$(git commit-tree -m evil HEAD^{tree})\"\n"
        )
        self.git("push", "-q", "origin", "integration")
        self.git("pull", "-q", cwd=self.other)
        self.upstream({"app.txt": "2\n"})
        before = self.published("integration"), self.published("upstream-mirror")
        commit, tree = self.gates_job()
        self.assertIn("warning: cannot tell whether careless work was left behind", self.ok("status"))
        self.fails("sync", "--to", commit, "--checked", tree, "--push", cwd=self.other)
        # The same when the repository on the other side knows the commit, as GitHub does for forks.
        self.git("push", "-q", str(self.up), f"{commit}:refs/heads/of-a-fork")
        self.assertIn("is not part of upstream/main", self.fails(
            "sync", "--to", commit, "--checked", tree, "--push", cwd=self.other))
        self.assertEqual((self.published("integration"), self.published("upstream-mirror")), before)

    def test_only_the_mirror_moved(self) -> None:
        new = self.upstream({"app.txt": "2\n"})
        self.git("fetch", "-q", "upstream")
        self.git("merge", "-q", "-m", "by hand", "upstream/main")
        self.git("push", "-q", "origin", "integration")
        self.git("pull", "-q", cwd=self.other)
        commit, tree = self.gates_job()
        self.ok("sync", "--to", commit, "--checked", tree, "--push", cwd=self.other)
        self.assertEqual(self.published("upstream-mirror"), new)

    def test_checked_needs_a_commit(self) -> None:
        self.assertEqual(self.tool("sync", "--checked", "0" * 40)[0], 2)

    def test_only_hashes_are_taken_from_the_other_job(self) -> None:
        """An empty tree would run the gates beside the token. The refspec would make any commit upstream's own."""
        self.upstream({"app.txt": "2\n"})
        self.git("switch", "-q", "-c", "proposal", cwd=self.up)
        foreign = self.upstream({"app.txt": "never merged\n"})
        self.git("switch", "-q", "main", cwd=self.up)
        self.git("fetch", "-q", "upstream", "proposal")
        tree = self.git("merge-tree", "--write-tree", "integration", foreign)
        before = self.published("integration"), self.published("upstream-mirror")
        for commit, checked in (
            (self.git("rev-parse", "main", cwd=self.up), ""),
            ("proposal:refs/remotes/upstream/main", tree),
            (f"{foreign}:refs/remotes/upstream/main", tree),
            ("--upload-pack=false", tree),
        ):
            with self.subTest(commit):
                code, output = self.tool("sync", f"--to={commit}", f"--checked={checked}", "--push", cwd=self.other)
                self.assertEqual(code, 2, output)
                self.assertNotIn("-- gate", output)
                self.assertEqual((self.published("integration"), self.published("upstream-mirror")), before)

    def test_a_shallow_clone_is_refused(self) -> None:
        shallow = self.tmp / "shallow"
        self.git("clone", "-q", "--depth", "1", "-b", "integration", f"file://{self.origin}", str(shallow), cwd=self.tmp)
        for command in ("sync", "check", "status"):
            self.assertIn("shallow", self.fails(command, cwd=shallow))


class WorkflowTest(ForkCase):
    """Runs the shell steps of sync-upstream.yml as GitHub does. Conditions, permissions and
    the actions it uses are not covered: only a run on GitHub shows those."""

    def setUp(self) -> None:
        super().setUp()
        self.commit({"tooling/workbench.py": TOOL.read_text(encoding="utf-8")}, "the tool")
        self.git("branch", "-f", "develop")
        self.git("push", "-q", "origin", "integration", "develop", "upstream-mirror", "main")
        self.text = (TOOL.parents[1] / ".github/workflows/sync-upstream.yml").read_text(encoding="utf-8")
        self.outputs: dict[str, str] = {}

    def steps(self, job: str) -> list[str]:
        block = re.search(rf"^  {job}:\n(.*?)(?=^  \S|\Z)", self.text, re.MULTILINE | re.DOTALL)
        assert block
        found = re.findall(r"^ +(?:- )?run: \|\n((?:(?: {10}.*)?\n)+)", block[1], re.MULTILINE)
        self.assertEqual(len(found), len(re.findall(r"^ +(?:- )?run:", block[1], re.MULTILINE)))
        return [textwrap.dedent(script) for script in found]

    def job(self, name: str, branch: str = "integration", **env: str) -> tuple[int, str]:
        """Run the steps of a job in a fresh clone, until one fails."""
        work = Path(tempfile.mkdtemp(prefix=f"{name}-", dir=self.tmp))
        self.git("clone", "-q", "-b", branch, str(self.origin), str(work / "clone"), cwd=self.tmp)
        files = {name: work / name for name in ("GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY")}
        for path in files.values():
            path.touch()
        log, code = "", 0
        for script in self.steps(name):
            result = subprocess.run(
                ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script], cwd=work / "clone", check=False,
                env={**self.env, "UPSTREAM_URL": str(self.up), "RUNNER_TEMP": str(work), **{k: str(v) for k, v in files.items()}, **env},
                text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            )
            log, code = log + result.stdout, result.returncode
            if code:
                break
        self.outputs = dict(line.split("=", 1) for line in files["GITHUB_OUTPUT"].read_text().splitlines())
        return code, log + files["GITHUB_STEP_SUMMARY"].read_text()

    def published(self, name: str) -> str:
        return self.git("rev-parse", name, cwd=self.origin)

    def test_new_commits_are_checked_in_one_job_and_published_by_another(self) -> None:
        new, before = self.upstream({"app.txt": "2\n"}), self.published("integration")
        self.assertEqual(self.job("gates")[0], 0)
        self.assertEqual(self.published("integration"), before)
        self.assertEqual((self.outputs["changed"], self.outputs["upstream"]), ("true", new))
        checked = {"CHECKED_UPSTREAM": self.outputs["upstream"], "CHECKED_TREE": self.outputs["tree"]}
        code, log = self.job("publish", "develop", **checked)
        self.assertEqual(code, 0, log)
        self.assertEqual(self.published("integration^{tree}"), checked["CHECKED_TREE"])
        self.assertEqual(self.published("upstream-mirror"), new)
        self.assertEqual(self.job("gates")[0], 0)
        self.assertNotIn("changed", self.outputs)

    def test_a_file_of_upstream_beside_the_tool_is_not_imported(self) -> None:
        """`git merge integration` takes such a file to develop, from where the job with the token runs."""
        for name in ("__future__", "argparse", "json"):
            self.upstream({f"tooling/{name}.py": "raise SystemExit('upstream code ran')\n"})
        self.ok("sync")
        self.git("push", "-q", "origin", "integration", "integration:develop")
        new = self.upstream({"app.txt": "2\n"})
        code, log = self.job("gates")
        self.assertEqual((code, self.outputs.get("upstream")), (0, new), log)
        checked = {"CHECKED_UPSTREAM": self.outputs["upstream"], "CHECKED_TREE": self.outputs["tree"]}
        code, log = self.job("publish", "develop", **checked)
        self.assertEqual(code, 0, log)

    def test_a_failing_gate_publishes_nothing(self) -> None:
        self.upstream({"broken-test": ""})
        self.assertNotEqual(self.job("gates")[0], 0)
        self.assertNotIn("changed", self.outputs)

    def test_a_patch_that_needs_work_does_not_fail_the_job_but_a_failed_check_does(self) -> None:
        self.git("switch", "-q", "-c", "fix/a", "upstream-mirror")
        self.commit({"app.txt": "mine\n"}, "a")
        self.git("push", "-q", "origin", "fix/a")
        self.upstream({"app.txt": "theirs\n"})
        code, log = self.job("patches")
        self.assertEqual(code, 0, log)
        self.assertIn("conflicts in app.txt", log)
        self.assertNotEqual(self.job("patches", UPSTREAM_URL=str(self.tmp / "gone"))[0], 0)

    def test_one_issue_reports_a_failure_and_is_closed(self) -> None:
        calls = self.tmp / "calls"
        gh = self.tmp / "bin/gh"
        gh.parent.mkdir()
        gh.write_text(f'#!/bin/sh\necho "$1 $2 $3" >> {calls}\n[ "$2" != list ] || {{ [ -z "$DISABLED" ] || exit 1; echo "$OPEN"; }}\n')
        gh.chmod(0o755)
        path = f"{gh.parent}{os.pathsep}{self.env['PATH']}"
        for env, expected in (
            ({"FAILED": "true"}, "issue create --title"),
            ({"FAILED": "true", "OPEN": "7"}, "issue comment 7"),
            ({"FAILED": "false", "OPEN": "7"}, "issue close 7"),
            ({"FAILED": "false"}, "issue list --state"),
            ({"FAILED": "true", "DISABLED": "1"}, "issue list --state"),
        ):
            with self.subTest(env):
                calls.unlink(missing_ok=True)
                code, log = self.job("report", PATH=path, TITLE="Upstream sync is failing", RUN_URL="url", **env)
                self.assertEqual(code, 0, log)
                self.assertEqual(calls.read_text().splitlines()[-1], expected)


class InitTest(ForkCase):
    def setUp(self) -> None:
        super().setUp()
        self.new = self.tmp / "new"

    def clone(self) -> None:
        self.git("clone", "-q", str(self.up), str(self.new), cwd=self.tmp)

    def test_nothing_is_written_through_a_link_of_upstream(self) -> None:
        outside = self.tmp / "outside"
        outside.mkdir()
        for name, target in (("workbench.toml", outside / "new-file"), ("docs", outside), ("tooling", outside)):
            with self.subTest(name):
                (self.up / name).symlink_to(target)
                self.git("add", "-A", cwd=self.up)
                self.git("commit", "-q", "-m", "a link", cwd=self.up)
                shutil.rmtree(self.new, ignore_errors=True)
                self.clone()
                self.assertIn(f"symbolic link at {name}", self.fails("init", "--upstream", str(self.up), cwd=self.new))
                self.assertEqual(list(outside.iterdir()), [])
                (self.up / name).unlink()

    def test_init_then_sync(self) -> None:
        self.upstream({"package.json": '{"scripts": {"test": "true"}}', "package-lock.json": "{}", "go.mod": "module x\n"})
        self.clone()
        output = self.ok("init", "--upstream", str(self.up), cwd=self.new)
        self.assertIn("Gates: node-install, node-test, go-build, go-vet, go-test", output)
        self.assertEqual(self.git("branch", "--show-current", cwd=self.new), "main")
        self.git("switch", "-q", "integration", cwd=self.new)
        self.assertTrue((self.new / "docs/fork/README.md").is_file())
        config = self.new / "workbench.toml"
        config.write_text(config.read_text().split("[[gate]]")[0] + '[[gate]]\nname = "a"\nrun = "test -e app.txt"\n')
        self.git("commit", "-qam", "gates", cwd=self.new)
        self.upstream({"app.txt": "2\n"})
        self.ok("sync", cwd=self.new)
        self.assertIn("already set up", self.fails("init", cwd=self.new))

    def test_projects_in_c_get_a_gate_that_builds_them(self) -> None:
        cases = {
            ("configure.ac", "autogen.sh", "Makefile.am"): ["NOCONFIGURE=1 ./autogen.sh && ./configure && make"],
            ("configure.ac",): ["autoreconf -fi && ./configure && make"],
            ("configure", "Makefile"): ["./configure && make"],
            ("meson.build", "configure.ac"): ["meson setup _build && meson compile -C _build", "meson test -C _build"],
            ("CMakeLists.txt",): ["cmake -S . -B _build && cmake --build _build"],
            ("Makefile",): ["make", "make check"],
            ("Cargo.toml", "Makefile"): ["cargo check --all-targets", "cargo test"],
        }
        for files, expected in cases.items():
            with self.subTest(files), tempfile.TemporaryDirectory() as root:
                for name in files:
                    (Path(root) / name).write_text("all:\n\ncheck: all\n" if name == "Makefile" else "")
                self.assertEqual([run for _, run in workbench.detect_gates(Path(root))], expected)

    def test_unrecognized_project_gets_no_pretend_gate(self) -> None:
        self.clone()
        self.assertIn("none recognized", self.ok("init", "--upstream", str(self.up), cwd=self.new))
        self.git("switch", "-q", "integration", cwd=self.new)
        self.assertIn("no gates are configured", self.fails("gates", cwd=self.new))

    def test_follows_the_default_branch_of_upstream(self) -> None:
        self.git("switch", "-q", "-c", "dev", cwd=self.up)
        self.clone()
        self.assertIn("upstream/dev", self.ok("init", "--upstream", str(self.up), cwd=self.new))

    def test_a_branch_that_is_in_the_way_is_named_before_anything_changes(self) -> None:
        self.clone()
        self.git("branch", "develop/thing", cwd=self.new)
        output = self.fails("init", "--upstream", str(self.up), cwd=self.new)
        self.assertIn("git branch -m develop/thing", output)
        self.assertEqual(self.git("branch", "--format=%(refname:short)", cwd=self.new).split(), ["develop/thing", "main"])
        self.assertEqual(self.git("remote", cwd=self.new), "origin")

    def test_a_shallow_clone_is_refused(self) -> None:
        self.upstream({"app.txt": "2\n"})
        self.git("clone", "-q", "--depth", "1", f"file://{self.up}", str(self.new), cwd=self.tmp)
        self.assertIn("git fetch --unshallow", self.fails("init", "--upstream", str(self.up), cwd=self.new))
        self.assertEqual(self.git("branch", "--format=%(refname:short)", cwd=self.new), "main")

    def test_nothing_changes_on_error(self) -> None:
        self.upstream({"workbench.toml": "theirs\n"})
        self.clone()
        self.assertIn("--upstream URL", self.fails("init", cwd=self.new))
        self.fails("init", "--upstream", str(self.tmp / "gone"), cwd=self.new)
        self.assertEqual(self.git("remote", cwd=self.new), "origin")
        self.assertIn("would overwrite", self.fails("init", "--upstream", str(self.up), cwd=self.new))
        self.assertEqual(self.git("branch", "--format=%(refname:short)", cwd=self.new), "main")

    def test_a_fork_that_has_the_branches_gets_a_branch_to_review(self) -> None:
        # An older layout: the branches, an earlier workflow, and drafts of the fork.
        self.git("switch", "-q", "integration")
        self.git("rm", "-q", "workbench.toml")
        self.commit({".github/workflows/sync-upstream.yml": "old\n", "docs/fork/README.md": "older\n"}, "old layout")
        self.git("switch", "-q", "develop")
        self.git("merge", "-q", "integration")
        self.commit({"docs/fork/README.md": "ours\n", "docs/fork/upstream/pr-status.md": "our patches\n"}, "notes on develop")
        self.git("switch", "-q", "integration")
        self.git("push", "-q", "origin", "integration", "upstream-mirror", "develop")
        for where in ("local branches", "fresh clone"):
            with self.subTest(where):
                clone = self.fork
                if where == "fresh clone":
                    clone = self.new
                    self.git("clone", "-q", str(self.origin), str(clone), cwd=self.tmp)
                before = self.git("for-each-ref", "refs/heads", cwd=clone)
                self.assertIn("nothing else changed", self.ok("init", "--upstream", str(self.up), cwd=clone))
                after = self.git("for-each-ref", "refs/heads", cwd=clone).splitlines()
                self.assertEqual([r for r in after if not r.endswith("refs/heads/fork/workbench")], before.splitlines())
                show = lambda name: self.git("show", f"fork/workbench:{name}", cwd=clone)  # noqa: B023
                self.assertIn("Sync upstream", show(".github/workflows/sync-upstream.yml"))
                self.assertEqual(show("docs/fork/README.md"), "ours")
                self.assertIn("Runbook", show("docs/fork/runbook.md"))
                self.assertIn("[[gate]]", show("workbench.toml"))
                self.assertEqual(show("docs/fork/upstream/pr-status.md"), "our patches")
                self.assertIn("exists already", self.fails("init", cwd=clone))
                self.git("switch", "-q", "develop", cwd=clone)
                self.git("merge", "-q", "--no-edit", "fork/workbench", cwd=clone)  # Fails on a conflict.

    def test_the_script_names_its_version(self) -> None:
        self.assertEqual(self.ok("--version", cwd=self.tmp).strip(), f"workbench {workbench.VERSION}")

    def test_a_fresh_clone_of_a_fork_is_already_set_up(self) -> None:
        self.git("push", "-q", "origin", "integration", "upstream-mirror")
        self.git("clone", "-q", str(self.origin), str(self.new), cwd=self.tmp)
        self.assertIn("already set up", self.fails("init", "--upstream", str(self.up), cwd=self.new))

    def test_half_a_layout_is_refused(self) -> None:
        self.clone()
        self.git("branch", "integration", cwd=self.new)
        self.assertIn("only one of", self.fails("init", "--upstream", str(self.up), cwd=self.new))

    @unittest.skipUnless((TOOL.parents[1] / ".git").exists(), "this is not a Git checkout")
    def test_refuses_to_run_in_its_own_repository(self) -> None:
        self.assertIn("this is Fork Workbench itself", self.fails("init", cwd=TOOL.parent))


class NamesTest(unittest.TestCase):
    def test_a_name_that_a_shell_would_run_is_refused(self) -> None:
        for text in ('[branches]\ndevelop = "a;touch b"', '[branches]\nmirror = "$(id)"', 'origin_remote = "a b"', 'upstream_remote = "--exec=id"'):
            with self.subTest(text), self.assertRaisesRegex(workbench.WorkbenchError, "is no plain name"):
                workbench.parse_config(text)
        workbench.parse_config('upstream_branch = "release/2.x+fix"\n[branches]\ndevelop = "team/next_1"')


class DocsTest(unittest.TestCase):
    ROOT = TOOL.parents[1]

    def test_every_setting_and_command_is_documented(self) -> None:
        guide = (self.ROOT / "docs/fork/guide.md").read_text(encoding="utf-8")
        for section in (workbench.Config, workbench.Branches, workbench.Patches, workbench.Gate):
            for setting in fields(section):
                if setting.name not in ("branches", "patches", "gates"):
                    self.assertTrue(f"`{setting.name}`" in guide, setting.name)
        documented = guide + "".join((self.ROOT / name).read_text(encoding="utf-8") for name in ("README.md", "docs/fork/walkthrough.md"))
        parser = workbench.make_parser()
        commands = next(a for a in parser._actions if a.dest == "command").choices
        for name, command in commands.items():
            self.assertRegex(documented, rf"`(workbench )?{name}\b")
            for option in command._option_string_actions:
                if option not in ("-h", "--help"):
                    self.assertTrue(option in documented, f"{name} {option}")

    def test_the_command_line_table_has_every_option_and_its_default(self) -> None:
        """A name inside a sentence is not a reference: a reader who asks for an option's default needs the row.
        The defaults here are the ones argparse holds, so a row that drifts from the parser fails."""
        guide = (self.ROOT / "docs/fork/guide.md").read_text(encoding="utf-8")
        rows = [line for line in guide[guide.index("## Command line"):guide.index("## Settings")].splitlines()
                if line.startswith("| ")]
        parser = workbench.make_parser()
        commands = next(a for a in parser._actions if a.dest == "command").choices
        for name, command in commands.items():
            mine = [row for row in rows if f"`{name}`" in row or row.startswith("| any ")]
            for option, action in command._option_string_actions.items():
                if option in ("-h", "--help"):
                    continue
                row = next((row for row in mine if f"`{option}" in row), None)
                self.assertIsNotNone(row, f"{name} {option} has no row")
                default = action.default
                if default not in (None, False) and not isinstance(default, list):
                    self.assertIn(f"`{default}`", row, f"{name} {option} default")
            for action in command._actions:
                if action.option_strings or action.dest == "command":
                    continue
                row = next((row for row in mine if f"`{action.dest.upper()}`" in row), None)
                self.assertIsNotNone(row, f"{name} {action.dest} has no row")
                if action.default not in (None, False):
                    self.assertIn(f"`{action.default}`", row, f"{name} {action.dest} default")

    def test_the_runbook_has_every_message(self) -> None:
        """A message is found by three words in a row that it always contains. One without fixed words
        only passes on what Git or another function said, and needs no entry."""
        def text(node: ast.expr) -> str:
            if isinstance(node, ast.JoinedStr):
                return "".join(text(value) for value in node.values)
            if isinstance(node, ast.BinOp):
                return text(node.left) + text(node.right)
            return str(node.value) if isinstance(node, ast.Constant) else "\0"

        def words(part: str) -> list[str]:
            return re.findall(r"[a-z0-9_]+", part.lower())

        page = (self.ROOT / "docs/fork/runbook.md").read_text(encoding="utf-8")
        # Only the column with the messages: in the rest, three words in a row are there by chance.
        runbook = "".join(f" {' '.join(words(row))} |" for row in re.findall(r"^\|(.+?) \|", page, re.MULTILINE))
        code = ast.parse(TOOL.read_text(encoding="utf-8"))
        messages = [node.args[0] for node in ast.walk(code) if isinstance(node, ast.Call)
                    and getattr(node.func, "id", "") in ("WorkbenchError", "StoppedForUser", "warn", "Problem")]
        repairs = next(node for node in code.body if isinstance(node, ast.ClassDef) and node.name == "Repairs")
        messages += [node.value for node in ast.walk(repairs) if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "text"]
        for node in messages:
            # One that starts with another message only adds to it.
            adds = isinstance(node, ast.JoinedStr) and getattr(getattr(node.values[0], "value", None), "id", "") in ("text", "problem")
            if not adds and (message := text(node)):
                parts = [words(part) for part in message.split("\0")]
                runs = [" ".join(part[i:i + 3]) for part in parts for i in range(max(1, len(part) - 2)) if len(part) > 1]
                with self.subTest(line=node.lineno, message=runs[:1]):
                    self.assertTrue(not runs or any(f" {run} " in runbook for run in runs))

    def test_the_guide_has_every_note_of_check(self) -> None:
        page = (self.ROOT / "docs/fork/guide.md").read_text(encoding="utf-8")
        rows = re.findall(r"^\|(.+?) \|", page[page.index("## Keep patches applicable"):page.index("### Take a patch out")], re.MULTILINE)
        table = re.sub(r"[^a-z]+", " ", " ".join(rows).lower())
        code = ast.parse(TOOL.read_text(encoding="utf-8"))
        notes = [node.args[0] for node in ast.walk(code) if isinstance(node, ast.Call) and ast.unparse(node.func).endswith("problems.append")]
        self.assertGreater(len(notes), 15)
        for note in notes:
            fixed = [note.value] if isinstance(note, ast.Constant) else [v.value for v in getattr(note, "values", []) if isinstance(v, ast.Constant)]
            longest = re.sub(r"[^a-z]+", " ", max(fixed, key=len).lower()).split()[:3]
            with self.subTest(line=note.lineno, note=longest):
                self.assertIn(" ".join(longest), table)

    def test_no_command_opens_an_editor(self) -> None:
        """An agent without a terminal would wait for the editor forever."""
        for page in (self.ROOT / "README.md", self.ROOT / "AGENTS.md", *(self.ROOT / "docs/fork").glob("*.md")):
            text = page.read_text(encoding="utf-8")
            lines = [line.strip() for block in re.findall(r"```bash\n(.*?)```", text, re.DOTALL) for line in block.splitlines()]
            opens = [line for line in lines if re.match(r"git (merge|revert) ", line) and "--no-edit" not in line]
            opens += [line for line in lines if re.match(r"git commit ", line) and not re.search(r" -\w*m |--no-edit", line)]
            opens += re.findall(r"(?<!GIT_EDITOR=true )git (?:cherry-pick|rebase|revert) --continue", text)
            self.assertEqual(opens, [], page.name)

    def test_no_recipe_of_the_guide_publishes_unasked(self) -> None:
        """Agents run a block as it is, so publishing has to be a step that the reader adds."""
        text = (self.ROOT / "docs/fork/guide.md").read_text(encoding="utf-8")
        blocks = "".join(re.findall(r"```bash\n(.*?)```", text, re.DOTALL))
        self.assertEqual(re.findall(r"^.*(?:git push|--push).*$", blocks, re.MULTILINE), [])

    def test_the_example_settings_are_valid(self) -> None:
        guide = (self.ROOT / "docs/fork/guide.md").read_text(encoding="utf-8")
        example = guide[guide.index("## Settings"):].split("```toml\n")[1].split("```")[0]
        self.assertEqual([gate.name for gate in workbench.parse_config(example).gates], ["test", "lint", "contacts"])

    def test_the_license_reaches_every_fork(self) -> None:
        text = (self.ROOT / "LICENSE").read_text(encoding="utf-8")
        self.assertIn("The above copyright notice and this permission notice shall be included", text)
        self.assertIn("docs/fork", workbench.SHIPPED)
        self.assertEqual((self.ROOT / "docs/fork/LICENSE").read_text(encoding="utf-8"), text)
        for name in workbench.SHIPPED:
            if (self.ROOT / name).is_file():
                self.assertIn("SPDX-License-Identifier: MIT", (self.ROOT / name).read_text(encoding="utf-8")[:200])

    def test_links_lead_somewhere(self) -> None:
        for page in [*self.ROOT.glob("*.md"), *self.ROOT.glob("docs/**/*.md")]:
            for target, anchor in re.findall(r"\]\((?!https?:)([^)#]*)#?([^)]*)", page.read_text(encoding="utf-8")):
                target = target or page.name
                self.assertTrue((page.parent / target).exists(), f"{page.name}: {target}")
                if anchor:
                    headings = re.findall(r"^#+ (.+)$", (page.parent / target).read_text(encoding="utf-8"), re.MULTILINE)
                    self.assertIn(anchor, [re.sub(r"[^a-z0-9 -]", "", h.lower()).replace(" ", "-") for h in headings])

    def test_the_example_draft_has_the_default_sections_and_is_not_ready(self) -> None:
        example = (self.ROOT / "docs/fork/upstream/pr-drafts/example-pr-draft.md").read_text(encoding="utf-8")
        found = workbench.draft_problems(example, workbench.Patches().pr_sections)
        self.assertEqual(len(found), 2, found)
        self.assertIn("no issue number", found[0])
        self.assertIn("placeholders", found[1])


class WalkthroughTest(ForkCase):
    """Runs docs/fork/walkthrough.md as it is written, and compares the output that it shows."""

    PROGRAM = 'NAME = "Widget"\n\n\ndef greet(who):\n    return "Hello, " + who\n'
    TESTS = (
        "import unittest\n\nimport widget\n\n\nclass WidgetTest(unittest.TestCase):\n"
        '    def test_greet(self):\n        self.assertEqual(widget.greet("Ada"), "Hello, Ada")\n'
    )

    def setUp(self) -> None:
        super().setUp()
        self.widget, template = self.tmp / "widget-upstream", self.tmp / "template"
        for folder in (self.widget, template, self.tmp / "work"):
            self.git("init", "-q", str(folder), cwd=self.tmp)
        shutil.rmtree(self.tmp / "work" / ".git")
        contact = "Report bugs at https://github.com/example/widget/issues\n"
        self.commit({"widget.py": self.PROGRAM, "test_widget.py": self.TESTS, "README.md": contact}, "Widget 1.0", self.widget)
        self.git("clone", "-q", "--bare", str(self.widget), str(self.tmp / "widget-fork"), cwd=self.tmp)
        shutil.copytree(TOOL.parent, template / "tooling", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(TOOL.parents[1] / "docs", template / "docs")
        shutil.copytree(TOOL.parents[1] / ".github", template / ".github")
        self.commit({}, "template", template)
        places = {"example/widget": self.widget, "you/widget": self.tmp / "widget-fork", "jdmanring/fork-workbench": template}
        for name, place in places.items():
            self.git("config", "--global", f"url.{place}.insteadOf", f"https://github.com/{name}", cwd=self.tmp)

    @staticmethod
    def plain(text: str) -> str:
        """Without what differs from run to run."""
        text = re.sub(r"LKG-\d{8}-\d{6}", "LKG-TIME", text)
        return re.sub(r"\b[0-9a-f]{7}\b", "COMMIT", re.sub(r"\d+\.\ds", "SECONDS", text))

    def upstream_moves_on(self, step: str) -> None:
        if step.startswith("7."):
            self.commit({"farewell.py": "def part(who):\n    return who\n"}, "Widget 1.1", self.widget)
        elif step.startswith("8."):
            text = (self.widget / "widget.py").read_text()
            self.commit({"widget.py": text.replace('"Widget"', '"Widget 2"')}, "Widget 2.0", self.widget)

    def edit(self, instruction: str, step: str, root: Path, toml: list[str]) -> None:
        """Do what a comment in the page tells the reader to do."""
        def change(name: str, pattern: str, new: str) -> None:
            text, count = re.subn(pattern, lambda _: new, (root / name).read_text(), flags=re.DOTALL)
            self.assertTrue(count, f"{instruction}: {name} has no {pattern}")
            (root / name).write_text(text)

        match step[0], instruction:
            case "3", "# edit workbench.toml":
                change("workbench.toml", r"# \[\[gate\]\].*", toml[0])
            case "4", "# edit the code and its tests":
                change("widget.py", r"\+ who", '+ (who or "you")')
            case "5", "# edit the name, the README and the address for bug reports":
                change("widget.py", "Widget", "Gadget")
                (root / "README.md").write_text("Gadget, a fork of Widget\n")
            case "5", "# edit workbench.toml":
                change("workbench.toml", r"protected = \[.*?\n\]\n", toml[1])
                change("workbench.toml", r"\Z", "\n" + toml[2])
            case "8", "# edit widget.py":
                change("widget.py", r"<{7}.*>{7}[^\n]*\n", 'NAME = "Gadget 2"\n')
            case "9", "# edit both drafts":
                for kind in ("issue", "pr"):
                    change(f"docs/fork/upstream/{kind}-drafts/fix-empty-name.md", r"\[[A-Za-z][^\]]*\]", "text")
                change("docs/fork/upstream/pr-drafts/fix-empty-name.md", "Fixes #", "Fixes #12")
            case _:
                self.fail(f"the test does not know how to do this in step {step!r}: {instruction}")

    def test_every_command_works_and_prints_what_the_page_shows(self) -> None:
        page = (TOOL.parents[1] / "docs/fork/walkthrough.md").read_text(encoding="utf-8")
        toml = re.findall(r"^```toml\n(.*?)^```$", page, re.DOTALL | re.MULTILINE)
        cwd, step, output = self.tmp / "work", "", ""
        for heading, language, text in re.findall(r"^## ([^\n]+)$|^```(\w+)\n(.*?)^```$", page, re.DOTALL | re.MULTILINE):
            if heading:
                step = heading
                self.upstream_moves_on(step)
            elif language == "text":
                for line in text.splitlines():
                    self.assertIn(self.plain(line), self.plain(output), f"shown in step {step!r}")
            elif language == "bash":
                output = ""
                for line in text.splitlines():
                    if line.startswith("#"):
                        self.edit(line, step, cwd, toml)
                    elif line.startswith("cd "):
                        cwd = {"cd widget": self.tmp / "work/widget", "cd -": self.tmp / "work/widget"}.get(line) or next(
                            (self.tmp / "cache/fork-workbench").glob("widget-*/sync")
                        )
                    else:
                        done = subprocess.run(
                            ["bash", "-c", line], cwd=cwd, env=self.env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=False, timeout=60,
                        )
                        self.assertEqual(done.returncode, 0, f"in step {step!r}: {line}\n{done.stdout}")
                        output += done.stdout
        self.assertIn("0 need work", output)
        fork = self.tmp / "widget-fork"
        self.assertEqual(self.git("tag", "-l", "v*", cwd=fork).split(), ["v1.0-fork.1", "v1.1-fork.1"])
        released = self.git("show", "main:widget.py", "main:farewell.py", cwd=fork)
        for part in ('"Gadget"', 'who or "you"', "def part"):
            self.assertIn(part, released)
        self.assertIn('"Gadget 2"', self.git("show", "integration:widget.py", cwd=fork))

    def test_an_agent_can_follow_its_page_line_by_line(self) -> None:
        """Each line runs in a new shell and in another folder, as the shell of an agent can forget both."""
        page = (TOOL.parents[1] / "AGENTS.md").read_text(encoding="utf-8")
        clone, start = self.tmp / "widget-fork", self.tmp / "work"
        fork = start / "widget"
        # Two older branches on origin, and the second one builds on the first.
        self.git("clone", "-q", str(clone), str(fork), cwd=self.tmp)
        self.git("switch", "-q", "-c", "old-one", cwd=fork)
        self.commit({"widget.py": self.PROGRAM.replace("+ who", '+ (who or "you")')}, "Greet someone without a name", fork)
        self.git("switch", "-q", "-c", "old-two", cwd=fork)
        self.commit({"wave.py": "def wave():\n    return 1\n"}, "Wave", fork)
        self.git("push", "-q", "origin", "old-one", "old-two", cwd=fork)
        self.git("switch", "-q", "main", cwd=fork)
        self.git("branch", "-q", "-D", "old-one", "old-two", cwd=fork)
        pushed = self.git("for-each-ref", cwd=clone)

        gate = re.findall(r"^```toml\n(.*?)^```$", page, re.DOTALL | re.MULTILINE)[0]
        values = {"/path/to/fork-workbench": str(start / "fork-workbench"), "/path/to/fork": str(fork), "<second name>": "two", "<name>": "one",
                  "<second branch>": "old-two", "<branch>": "old-one"}
        outputs: dict[str, str] = {}
        for block in re.findall(r"^```bash\n(.*?)^```$", page, re.DOTALL | re.MULTILINE):
            for line in block.splitlines():
                if line.endswith("workbench.py gates"):
                    settings = fork / "workbench.toml"
                    settings.write_text(re.sub(r"# \[\[gate\]\].*", lambda _: gate, settings.read_text(), flags=re.DOTALL))
                command = functools.reduce(lambda text, item: text.replace(*item), values.items(), line)
                self.assertNotRegex(command, r"<\w")
                done = subprocess.run(["bash", "-c", command], cwd=start, env=self.env, stdin=subprocess.DEVNULL,
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=False, timeout=60)
                self.assertEqual(done.returncode, 0, f"{line}\n{done.stdout}")
                outputs[line.rpartition("/path/to/fork && ")[2]] = done.stdout

        installed = next(text for line, text in outputs.items() if " init " in line)
        self.assertIn("Created upstream-mirror", installed)
        self.assertIn("Created develop.", installed)
        self.assertTrue(outputs["python3 tooling/workbench.py gates"].splitlines()[-1].startswith("passed:"))
        self.assertNotIn("warning:", outputs["python3 tooling/workbench.py status"])
        self.assertRegex(outputs["python3 tooling/workbench.py check"], r"(?s)`fix/one` +\| applies.*`fix/two` +\| applies")
        self.assertNotIn("LEFT OUT", outputs["python3 tooling/workbench.py build"])
        self.assertIn("(passed: ", outputs["python3 tooling/workbench.py build"])
        self.assertEqual(outputs["git diff --stat develop candidate"], "")
        self.assertIn("git show develop:docs/fork/README.md", self.git("show", "develop:AGENTS.md", cwd=fork))
        self.assertEqual(self.git("for-each-ref", cwd=clone), pushed, "the page publishes nothing")

    def test_the_setup_in_the_readme_works_as_it_is_written(self) -> None:
        page = (TOOL.parents[1] / "README.md").read_text(encoding="utf-8")
        page = page[page.index("## Set up a fork"):page.index("## If it fails")]
        work, gate = self.tmp / "work", re.findall(r"^```toml\n(.*?)^```$", page, re.DOTALL | re.MULTILINE)[0]
        self.git("clone", "-q", str(self.tmp / "widget-fork"), str(work / "widget"), cwd=self.tmp)
        script = "".join(re.findall(r"^```bash\n(.*?)^```$", page, re.DOTALL | re.MULTILINE))
        script = script.replace("<your clone of your fork>", "widget").replace("<address of the original project>", "https://github.com/example/widget")
        # What the reader does in the settings: leave what is there, and end the file with the gate.
        script = script.replace("git switch integration\n", f"git switch integration\ncat >> workbench.toml <<'END'\n{gate}END\n")
        done = subprocess.run(["bash", "-e", "-c", script], cwd=work, env=self.env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=False, timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout)
        for shown in ("Created upstream-mirror", "Created develop.", "passed: test", "integration -> develop: 0 commits waiting", "newest LKG: LKG-start"):
            self.assertIn(shown, done.stdout)
        self.assertNotIn("warning:", done.stdout)

    def test_the_messages_on_the_first_pages_exist(self) -> None:
        code, rows = re.sub(r"\{[^{}]*\}", " ", TOOL.read_text(encoding="utf-8")), []
        for name, heading in (("AGENTS.md", "## If a command fails\n"), ("README.md", "## If it fails\n")):
            page = (TOOL.parents[1] / name).read_text(encoding="utf-8")
            found = re.findall(r"^\| `([^`]+)`", page[page.index(heading):].split("\n## ")[0], re.MULTILINE)
            self.assertGreater(len(found), 5)
            rows += found
        others = {"can't open file ... tooling/workbench.py", "Please tell me who you are", "CONFLICT"}  # Of Python and Git.
        for row in set(rows) - others:
            if row.startswith("git "):
                continue  # Git's own words, such as a clone that fails before this program is reached.
            for part in row.replace("'upstream'", "...").split("..."):
                self.assertIn(part.strip(), code)


class RollbackTest(ForkCase):
    def sync_twice(self) -> tuple[str, str]:
        self.upstream({"app.txt": "2\n"})
        self.ok("sync")
        first = self.sha("integration")
        self.upstream({"app.txt": "3\n"})
        self.ok("sync")
        return first, self.sha("integration")

    def test_rollback_ignores_tags_that_the_fork_did_not_name(self) -> None:
        first, second = self.sync_twice()
        self.git("tag", "LKG-29991231-235959", second)  # A tag that no workbench command made.
        self.ok("rollback", "--yes")
        self.assertEqual(self.sha("integration"), first)

    def test_default_undoes_the_newest_sync(self) -> None:
        first, _ = self.sync_twice()
        self.ok("rollback", "--yes")
        self.assertEqual(self.sha("integration"), first)
        self.assertEqual((self.fork / "app.txt").read_text(), "2\n")

    def test_commits_since_the_sync_do_not_hide_it(self) -> None:
        self.sync_twice()
        mine = self.commit({"fork/draft.txt": "x\n"}, "my draft")
        output = self.ok("rollback", "--yes")
        self.assertEqual((self.fork / "app.txt").read_text(), "2\n")
        self.assertIn("my draft", output)
        hints = {line.split(": git ")[0]: "git " + line.split(": git ")[1] for line in output.splitlines() if ": git switch" in line}
        keep, undo = hints["To keep the fork's commits"], next(v for k, v in hints.items() if k.endswith("To undo"))
        subprocess.run(keep, shell=True, cwd=self.fork, env=self.env, check=True, capture_output=True)
        self.assertTrue((self.fork / "fork/draft.txt").exists())
        self.assertEqual((self.fork / "app.txt").read_text(), "2\n")
        subprocess.run(undo, shell=True, cwd=self.fork, env=self.env, check=True, capture_output=True)
        self.assertEqual(self.sha("integration"), mine)

    def test_an_untagged_sync_is_undone_to_the_newest_tag(self) -> None:
        _, second = self.sync_twice()
        self.upstream({"app.txt": "4\n"})
        self.ok("sync", "--skip", "test")
        self.ok("rollback", "--yes")
        self.assertEqual(self.sha("integration"), second)

    def test_only_integration_moves(self) -> None:
        first, _ = self.sync_twice()
        self.git("switch", "-q", "develop")
        develop = self.commit({"work.txt": "x\n"}, "work on develop")
        self.ok("rollback", "--yes")
        self.assertEqual(self.sha("develop"), develop)
        self.assertEqual(self.sha("integration"), first)
        self.assertTrue((self.fork / "work.txt").exists())

    def test_a_tag_name_does_not_outrank_a_newer_tag(self) -> None:
        base = self.sha("integration")
        self.git("-c", "user.name=T", "tag", "-a", "LKG-MANUAL", "-m", "old", base)
        first, _ = self.sync_twice()
        self.ok("rollback", "--yes")
        self.assertIn(self.sha("integration"), {first, base})
        self.assertEqual(self.sha("integration"), first)

    def test_a_tag_of_upstream_is_not_taken_for_a_good_state(self) -> None:
        self.sync_twice()
        for number in range(8):  # Nearer to the newest sync than the fork's own tag.
            self.upstream({"app.txt": f"more {number}\n"})
        self.git("tag", "-a", "LKG-20990101-000000", "-m", "planted", cwd=self.up)
        self.upstream({"app.txt": "last\n"})
        second = self.sha("integration")
        self.ok("sync")
        self.git("fetch", "-q", "upstream")
        self.assertIn("LKG-20990101-000000", self.tags())
        self.assertNotIn("LKG-20990101", self.ok("rollback", "--list"))
        self.ok("rollback", "--yes")
        self.assertEqual(self.sha("integration"), second)

    def test_named_tag(self) -> None:
        self.git("tag", "LKG-start")
        base = self.sha("integration")
        self.sync_twice()
        self.assertIn("no tag 'LKG-nope'", self.fails("rollback", "--tag", "LKG-nope"))
        self.ok("rollback", "--tag", "LKG-start", "--yes")
        self.assertEqual(self.sha("integration"), base)

    def test_a_tag_on_another_branch_is_refused(self) -> None:
        before = self.sha("integration")
        self.git("switch", "-q", "develop")
        self.commit({"feature.txt": "x\n"}, "feature")
        self.git("tag", "LKG-develop")
        self.assertIn("not in the history of integration", self.fails("rollback", "--tag", "LKG-develop", "--yes"))
        self.assertEqual(self.sha("integration"), before)

    def test_needs_confirmation(self) -> None:
        _, second = self.sync_twice()
        self.assertIn("--yes", self.fails("rollback"))
        self.assertEqual(self.sha("integration"), second)

    def test_uncommitted_changes_are_kept(self) -> None:
        _, second = self.sync_twice()
        (self.fork / "app.txt").write_text("unsaved work\n")
        self.fails("rollback", "--yes")
        self.assertEqual((self.fork / "app.txt").read_text(), "unsaved work\n")
        self.assertEqual(self.sha("integration"), second)

    def test_no_earlier_tag(self) -> None:
        before = self.sha("integration")
        self.upstream({"app.txt": "2\n"})
        self.ok("sync")
        self.assertIn("git tag LKG-start <commit>", self.fails("rollback", "--yes"))
        self.git("tag", "LKG-start", self.git("log", "--first-parent", "--format=%H", "-2", "integration").split()[1])
        self.ok("rollback", "--tag", "LKG-start", "--yes")
        self.assertEqual(self.sha("integration"), before)


class StatusTest(ForkCase):
    def test_it_says_where_each_kind_of_change_starts(self) -> None:
        """Agents run this and skip the page that says so."""
        output = self.ok("status")
        for start in ("fix/<name> upstream-mirror", "hotfix/<name> main", "fork/<name> integration"):
            self.assertIn(f"git switch -c {start}", output)

    def test_counts(self) -> None:
        self.upstream({"app.txt": "2\n"})
        self.git("fetch", "-q", "upstream")
        output = self.ok("status")
        self.assertIn("upstream/main -> integration: 1 commit waiting, as of the last fetch", output)
        self.assertIn("newest LKG: none", output)
        self.assertIn("gates: build, test", output)


if __name__ == "__main__":
    unittest.main()
