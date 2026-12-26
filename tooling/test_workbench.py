#!/usr/bin/env python3
"""End-to-end tests: every case runs workbench.py on real, throwaway repositories.

    python3 tooling/test_workbench.py                     all tests
    python3 tooling/test_workbench.py SyncTest            one class
    python3 tooling/test_workbench.py SyncTest.test_conflict_is_repaired_and_continued
"""

import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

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

    def git(self, *args: str, cwd: Path | None = None, check: bool = True) -> str:
        result = subprocess.run(
            ["git", *args], cwd=cwd or self.fork, env=self.env, capture_output=True, text=True, check=False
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
        self.assertIn("Commit or stash", self.fails("sync"))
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

    def test_unreachable_upstream_is_a_failure(self) -> None:
        self.git("remote", "set-url", "upstream", str(self.tmp / "gone"))
        self.assertIn("fetch", self.fails("sync"))

    def test_failing_gate_blocks_and_blames_upstream(self) -> None:
        before = self.sha("integration")
        self.upstream({"broken-test": "x\n"})
        output = self.fails("sync")
        self.assertIn("The cause is upstream", output)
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

    def test_continue_runs_the_gates_again(self) -> None:
        self.upstream({"broken-test": "x\n"})
        self.fails("sync")
        self.assertIn("gate test failed", self.fails("sync", "--continue"))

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

    def test_rewritten_upstream_needs_consent(self) -> None:
        self.git("commit", "-q", "--amend", "-m", "rewritten", cwd=self.up)
        self.upstream({"app.txt": "2\n"})
        before = self.sha("upstream-mirror")
        self.assertIn("rewrote its history", self.fails("sync"))
        self.assertEqual(self.sha("upstream-mirror"), before)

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

    def test_missing_config(self) -> None:
        (self.fork / "workbench.toml").unlink()
        self.assertIn("workbench.toml not found", self.fails("status"))

    def test_outside_a_repository(self) -> None:
        self.assertIn("not inside a Git working tree", self.fails("status", cwd=self.tmp))


class RollbackTest(ForkCase):
    def sync_twice(self) -> tuple[str, str]:
        self.upstream({"app.txt": "2\n"})
        self.ok("sync")
        first = self.sha("integration")
        self.upstream({"app.txt": "3\n"})
        self.ok("sync")
        return first, self.sha("integration")

    def test_default_undoes_the_newest_sync(self) -> None:
        first, _ = self.sync_twice()
        self.ok("rollback", "--yes")
        self.assertEqual(self.sha("integration"), first)
        self.assertEqual((self.fork / "app.txt").read_text(), "2\n")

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

    def test_named_tag(self) -> None:
        self.git("tag", "LKG-start")
        base = self.sha("integration")
        self.sync_twice()
        self.assertIn("no tag 'LKG-nope'", self.fails("rollback", "--tag", "LKG-nope"))
        self.ok("rollback", "--tag", "LKG-start", "--yes")
        self.assertEqual(self.sha("integration"), base)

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
        self.assertIn("no LKG tag is older", self.fails("rollback", "--yes"))


class StatusTest(ForkCase):
    def test_counts(self) -> None:
        self.upstream({"app.txt": "2\n"})
        self.git("fetch", "-q", "upstream")
        output = self.ok("status")
        self.assertIn("upstream/main -> integration: 1 commit waiting", output)
        self.assertIn("newest LKG: none", output)
        self.assertIn("gates: build, test", output)


if __name__ == "__main__":
    unittest.main()
