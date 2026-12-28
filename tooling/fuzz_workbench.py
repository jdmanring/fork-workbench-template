#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 James Manring. The license text is in docs/fork/LICENSE.
"""Random careless work in small forks, repaired with nothing but the steps that 'status' prints.

    python3 tooling/fuzz_workbench.py 200              # 200 forks, from a random seed
    python3 tooling/fuzz_workbench.py 1 --seed 4711 -v # one fork again, with everything that was done in it

Run it after a change to the class Repairs. Every change that a fork gets carries a mark, so that the marks tell what is
where. A fork passes if every printed step works, the warnings end, no mark is lost from develop or from all branches,
no block of code is there twice, and a rebuild then holds every mark that develop has. Nobody reads the text of a conflict here: both sides are kept."""

from __future__ import annotations

import argparse
import collections
import os
import random
import re
import shlex
import subprocess
import sys
import traceback
from concurrent.futures import ProcessPoolExecutor

from test_workbench import TOOL, PatchCase

KEEP_BOTH = (
    "git diff --name-only --diff-filter=U | sort -u | while read -r f; do "
    "sed -i.bak -e '/^<<<<<<< /d' -e '/^=======$/d' -e '/^>>>>>>> /d' \"$f\"; rm \"$f.bak\"; git add \"$f\"; done; "
)
MARK = r"\bmark\d+x"
FUNCTIONS = 40  # In guard.c. Patches add the same check to different ones, which is no second copy.
TWINS = 2  # Files with blocks of code that look like each other. Git can merge such a block twice without a conflict.


def block(name: str) -> str:
    return f"{name}\nint start(void)\n{{\n\t{name[1:]};\n\treturn 0;\n}}\n\nint flush(void)\n{{\n\told;\n\treturn 0;\n}}\n\nint fd(void)\n{{\n\treturn 1;\n}}\n\n"


class Fork(PatchCase):
    def runTest(self) -> None:
        """unittest wants one."""

    def bash(self, script: str) -> tuple[int, str]:
        done = subprocess.run(["bash", "-c", script], cwd=self.fork, env=self.env, capture_output=True, text=True, errors="replace", check=False)
        return done.returncode, done.stdout + done.stderr

    def marks(self, *revisions: str) -> set[str]:
        """The marks in the files of these revisions. Without one: in the files that are checked out."""
        return set(re.findall(MARK, self.bash(f"git grep -hIE 'mark[0-9]+x' {shlex.join(revisions)}")[1]))

    def marks_anywhere(self) -> set[str]:
        names = self.git("for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes/origin").split()
        return self.marks(*(name for name in names if not re.search(r"/candidate$|/workbench/|/HEAD$", name))) | self.marks()


class Run:
    CAREFUL = ("upstream_moves", "sync", "update_develop", "patch", "twin", "guard", "build_on_a_patch", "take", "take", "take", "more", "fork_only", "release", "build", "renew", "hotfix")
    CARELESS = (
        "stray", "two_jobs_in_one", "develop_into_integration", "patch_into_integration", "upstream_by_hand", "patch_from_the_wrong_branch",
        "rebase_onto_the_fork", "fork_into_patch", "change_a_patch_on_develop", "revert_a_merge", "squash", "amend", "drop_a_branch",
        "undo_on_develop", "delete_a_file", "rename_a_file", "rebase_develop", "commit_on_main", "commit_on_mirror", "main_into_develop", "rollback",
    )

    def __init__(self, seed: int) -> None:
        self.random, self.log = random.Random(seed), []
        self.number = self.clock = 0
        self.asked = self.by_hand = False
        self.patches: list[str] = []
        self.undone: set[str] = set()
        self.fork = fork = Fork()
        fork.setUp()
        self.settled = False
        twins = {f"twin{number}.c": block("#if first") + "#endif\n" for number in range(TWINS)}
        fork.upstream({"shared.txt": "".join(f"line {number}\n" for number in range(200)), **twins,
                       "guard.c": "".join(f"int f{number}(char *p)\n{{\n\twork{number}(p);\n}}\n\n" for number in range(FUNCTIONS))})
        fork.ok("sync")
        fork.git("switch", "-q", "develop")
        fork.git("merge", "-q", "--no-edit", "integration")
        fork.git("branch", "-f", "main", "upstream-mirror")

    # ── Tools of the work below ──

    def tick(self) -> None:
        """In the same second, a cherry-pick onto the same commit would give the same commit."""
        self.clock += 1
        now = f"2026-01-01T{self.clock // 3600:02}:{self.clock // 60 % 60:02}:{self.clock % 60:02}Z"
        self.fork.env |= {"GIT_AUTHOR_DATE": now, "GIT_COMMITTER_DATE": now}

    def do(self, script: str) -> bool:
        self.tick()
        code, _ = self.fork.bash(f"set -e; {script}")
        if code:
            self.fork.bash("git merge --abort; git cherry-pick --abort; git revert --abort; git rebase --abort; git reset -q --hard")
        self.log.append(f"{'   ' if code == 0 else 'xx '}{script}")
        return code == 0

    def tool(self, *args: str) -> tuple[int, str]:
        self.tick()
        code, output = self.fork.tool(*args)
        self.log.append(f"   {' '.join(args)}: exit status {code}")
        return code, output

    def mark(self) -> str:
        self.number += 1
        return f"mark{self.number}x"

    def edit(self, *kinds: str) -> str:
        """Commands that make one change with a mark of its own, and stage it."""
        kind, mark = self.random.choice(kinds or ("file", "shared")), self.mark()
        # One time in four the same line, so that branches conflict with each other.
        line = 100 if self.random.random() < 0.25 else self.number * 9 % 190 + 1
        if kind == "twin":
            name = f"twin{self.number % TWINS}.c"
            return f"sed -i.bak '$d' {name}; rm {name}.bak; printf '%s\\n' {shlex.quote(block(f'#elif {mark}') + '#endif')} >> {name}; git add {name}"
        if kind == "guard":
            lines = f"\\tif (!p) {{ // {mark}\\n\\t\\tlog_error(p);\\n\\t\\treturn -EINVAL;\\n\\t}}\\n"
            return f"perl -pi -e 's/^(?=\\twork{self.number % FUNCTIONS}\\()/{lines.replace('//', '#')}/' guard.c; git add guard.c"
        if kind == "own":
            return f"echo {mark} >> README.md; git add README.md"
        if kind == "shared":
            return f"sed -i.bak '{line}s/$/ {mark}/' shared.txt; rm shared.txt.bak; git add shared.txt"
        return f"echo {mark} > m{self.number}.txt; git add m{self.number}.txt"

    def on(self, branch: str, *kinds: str, message: str = "work") -> bool:
        return self.do(f"git switch -q {branch}; {self.edit(*kinds)}; git commit -qm '{message} {self.number}'")

    def some_patch(self) -> str:
        return self.random.choice(self.patches or ["no-patch-yet"])

    # ── Careful work ──

    def upstream_moves(self) -> None:
        self.tick()
        mark, kind = self.mark(), self.random.choice(("file", "shared", "readme", "twin"))
        if kind == "file":
            self.fork.upstream({f"m{self.number}.txt": f"{mark}\n"})
        elif kind == "readme":
            self.fork.upstream({"README.md": f"upstream {mark}\n"})
            self.undone.add(mark)  # The next one replaces it.
        elif kind == "twin":
            self.upstream_moves_beside(f"twin{self.random.randrange(TWINS)}.c")
            self.undone.add(mark)
        else:
            lines = (self.fork.up / "shared.txt").read_text().split("\n")
            lines[99 if self.random.random() < 0.25 else self.number * 9 % 190] += f" {mark}"
            self.fork.upstream({"shared.txt": "\n".join(lines)})
        self.log.append(f"   upstream changes a {kind}: {mark}")

    def upstream_moves_beside(self, name: str) -> None:
        """Change the code that the blocks of the patches look like."""
        self.fork.upstream({name: re.sub(r"\t(old|new\d+);", f"\tnew{self.number};", (self.fork.up / name).read_text(), count=1)})

    def sync(self) -> None:
        self.do("git switch -q develop")
        self.tool("sync")

    def update_develop(self) -> None:
        self.do("git switch -q develop; git merge -q --no-edit integration")

    def patch(self, start: str = "upstream-mirror") -> None:
        name = f"fix/p{len(self.patches)}"
        if self.on(f"-c {name} {start}", message=name):
            self.patches.append(name)

    def twin(self) -> None:
        name = f"fix/p{len(self.patches)}"
        if self.on(f"-c {name} upstream-mirror", "twin", message=name):
            self.patches.append(name)
            if self.random.random() < 0.6:  # By chance alone, this order is too rare.
                self.upstream_moves_beside(f"twin{self.number % TWINS}.c")
                self.log.append("   upstream changes the code beside it")
                self.sync()
                self.update_develop()
                self.do(f"git switch -q develop; git cherry-pick upstream-mirror..{name}")

    def guard(self) -> None:
        name = f"fix/p{len(self.patches)}"
        if self.on(f"-c {name} upstream-mirror", "guard", message=name):
            self.patches.append(name)
            self.do(f"git switch -q develop; git cherry-pick upstream-mirror..{name}")

    def guarded_once(self) -> bool:
        """Whether each check in guard.c is there once: every one has a mark of its own."""
        found = re.findall(MARK, self.fork.bash("git show develop:guard.c")[1])
        return len(found) == len(set(found))

    def doubled(self, branch: str) -> bool:
        heads = re.findall(rf"^.*:#elif ({MARK})", self.fork.bash(f"git grep -E '^#elif' {branch}")[1], re.MULTILINE)
        return len(heads) > len(set(heads))

    def build_on_a_patch(self) -> None:
        """If the other one has a block, this one changes it."""
        name, last = f"fix/p{len(self.patches)}", "$(git grep -l '^#elif' -- 'twin*.c' | tail -1)"
        change = f"f={last}; if [ -n \"$f\" ]; then sed -i.bak 's/^\\(#elif .*\\)$/\\1 {self.mark()}/' \"$f\"; rm \"$f.bak\"; else {self.edit('file')}; fi"
        if self.do(f"git switch -q -c {name} {self.some_patch()}; {change}; git add -A; git commit -qm '{name}'"):
            self.patches.append(name)

    def take(self) -> None:
        name = self.some_patch()
        how = self.random.choice((f"git cherry-pick $(git merge-base upstream-mirror {name})..{name}", f"git merge -q --no-edit {name}"))
        self.do(f"git switch -q develop; {how}")

    def more(self) -> None:
        self.on(self.some_patch(), message="more")

    def renew(self) -> None:
        self.do(f"git fetch -q upstream; git rebase -q upstream/main {self.some_patch()}")

    def fork_only(self) -> None:
        self.on("integration", "own")

    def build(self) -> None:
        self.do("git switch -q develop")
        self.tool("build")

    def release(self) -> None:
        self.do("git switch -q develop")
        self.tool("release", "--tag", f"v{self.clock}")

    def hotfix(self) -> None:
        name = f"hotfix/h{self.number + 1}"
        if self.on(f"-c {name} main", message=name):
            self.do(f"git switch -q main; git merge -q --no-ff --no-edit {name}")

    # ── Careless work ──

    def stray(self) -> None:
        self.on("develop", "file", "shared", "own")

    def two_jobs_in_one(self) -> None:
        self.do(f"git switch -q develop; {self.edit('own')}; {self.edit('file')}; git commit -qm 'two jobs'")

    def develop_into_integration(self) -> None:
        self.do(f"git switch -q integration; git merge -q --no-edit {self.random.choice(('--no-ff', '--ff'))} develop")

    def patch_into_integration(self) -> None:
        name = self.some_patch()
        how = self.random.choice((f"git cherry-pick $(git merge-base upstream-mirror {name})..{name}", f"git merge -q --no-edit {name}"))
        self.do(f"git switch -q integration; {how}")

    def upstream_by_hand(self) -> None:
        self.do(f"git fetch -q upstream; git switch -q {self.random.choice(('develop', 'integration'))}; git merge -q --no-edit upstream/main")

    def patch_from_the_wrong_branch(self) -> None:
        self.patch(self.random.choice(("develop", "integration")))
        if self.random.random() < 0.5:
            self.do(f"git switch -q develop; git merge -q --no-edit {self.patches[-1]}")

    def rebase_onto_the_fork(self) -> None:
        self.do(f"git rebase -q {self.random.choice(('develop', 'integration'))} {self.some_patch()}")

    def fork_into_patch(self) -> None:
        self.do(f"git switch -q {self.some_patch()}; git merge -q --no-edit {self.random.choice(('develop', 'integration'))}")

    def change_a_patch_on_develop(self) -> None:
        self.do(f"git switch -q develop; {self.touch_a_mark()}; git commit -qam 'change it'")

    def touch_a_mark(self) -> str:
        line = "$(grep -n 'line [0-9]* mark' shared.txt | head -1 | cut -d: -f1)"
        return f"sed -i.bak \"{line}s/$/ {self.mark()}/\" shared.txt; rm shared.txt.bak"

    def revert_a_merge(self) -> None:
        self.do("git switch -q integration; git revert --no-edit -m 1 $(git log --first-parent --merges --format=%h --grep='^Merge branch' -1)")

    def squash(self) -> None:
        self.do(f"git switch -q develop; git merge -q --squash {self.some_patch()}; git commit -qm squash")

    def amend(self) -> None:
        self.do(f"git switch -q {self.some_patch()}; {self.edit()}; git commit -q --amend --no-edit")

    def drop_a_branch(self) -> None:
        name = self.some_patch()
        if self.do(f"git switch -q develop; git branch -D {name}"):
            self.patches = [*(other for other in self.patches if other != name)] or ["no-patch-yet"]

    def undo_on_develop(self) -> None:
        last = self.fork.git("log", "--no-merges", "--format=%h", "-1", "develop")
        marks = set(re.findall(rf"^\+.*?({MARK})$", self.fork.git("show", last), re.MULTILINE))
        if marks and self.do(f"git switch -q develop; git revert --no-edit {last}"):
            self.undone |= marks

    def delete_a_file(self) -> None:
        branch = self.random.choice(("develop", "integration"))
        files = self.fork.git("ls-tree", "--name-only", branch).split()
        name = max((name for name in files if name.startswith("m")), default="none")
        marks = self.fork.marks(branch, "--", name)
        if self.do(f"git switch -q {branch}; git rm -q {name}; git commit -qm delete"):
            self.undone |= marks

    def rename_a_file(self) -> None:
        branch = self.random.choice(("develop", "integration"))
        self.do(f"git switch -q {branch}; old=$(git ls-files 'm*.txt' | tail -1); git mv $old moved-$old; git commit -qm rename")

    def rebase_develop(self) -> None:
        self.do(f"git fetch -q upstream; git switch -q develop; git rebase -q {self.random.choice(('upstream/main', 'integration'))}")

    def commit_on_main(self) -> None:
        self.on("main", "file", "shared", "own")

    def commit_on_mirror(self) -> None:
        self.on("upstream-mirror")

    def main_into_develop(self) -> None:
        self.do("git switch -q develop; git merge -q --no-edit main")

    def rollback(self) -> None:
        self.tool("rollback", "--yes")

    def second_clone(self) -> None:
        """Somebody else goes on, in a clone where most branches are on origin alone."""
        fork, second = self.fork, self.fork.tmp / "second"
        self.do("git push -q --force origin --all; git push -q --force origin --tags")
        fork.git("clone", "-q", "-b", "develop", str(fork.origin), str(second), cwd=fork.tmp)
        fork.fork = second
        if self.random.random() < 0.7:
            self.do(f"git remote add upstream '{fork.up}'; git fetch -q upstream")

    def leave_edits(self) -> None:
        self.do("git switch -q develop")
        edits = (f"echo {self.mark()} > app.txt", f"echo {self.mark()} >> README.md", self.edit("file"), self.edit("shared"), self.touch_a_mark())
        self.do(self.random.choice(edits))

    def leave_a_conflict(self) -> None:
        self.tick()
        self.fork.bash("git switch -q develop; git merge -q --no-edit integration || git merge -q --no-edit upstream/main || git cherry-pick fix/p0")
        self.log.append("   merged until something stopped")

    # ── What has to hold ──

    def step(self, step: str, output: str) -> str | None:
        """Do one printed step. Returns what is wrong, or None."""
        comment = step.partition("  # ")[2]
        script = step.partition("  # ")[0].replace("<name>", f"found{self.clock}").replace("<what it does>", "found")
        script = script.replace("python3 tooling/workbench.py", f"'{sys.executable}' '{TOOL}'")
        self.settled |= "in each" in step or "CONFLICT" in comment
        if step.startswith("in each"):
            script = KEEP_BOTH + ("git commit -q --no-edit" if "git commit" in step else "GIT_EDITOR=true git rebase --continue" if "git rebase" in step else "true")
        self.tick()
        code, text = self.fork.bash(script)
        self.log.append(f"  {code} {step}")
        if code and "CONFLICT" in text and "stops with CONFLICT" in comment:
            return None  # The next step is to settle it.
        if code and "CONFLICT" in text and "stops with CONFLICT" in output:
            self.log.append("    keep both sides")
            self.settled = True
            if "git rebase" in script:
                again = f"{KEEP_BOTH} GIT_EDITOR=true git rebase --continue && break"
                code, text = self.fork.bash(f"for i in 1 2 3 4 5 6; do {again}; done; test ! -d .git/rebase-merge && {script}")
            elif "git merge" in script:
                code, text = self.fork.bash(KEEP_BOTH + "git commit -q --no-edit")
            else:
                again = f"{KEEP_BOTH} GIT_EDITOR=true git cherry-pick --continue && break"
                code, text = self.fork.bash(f"for i in 1 2 3 4 5 6; do {again}; done; test ! -e .git/CHERRY_PICK_HEAD")
        if code:
            self.log.append(text)
            return f"a step failed: {step}"
        return None

    def follow_status(self) -> str | None:
        output = ""
        for _ in range(25):
            code, output = self.tool("status")
            if code:
                return f"status failed: {output[-400:]}"
            if "warning:" not in output:
                return None
            self.log.append(output[output.index("warning:"):].partition("\n")[0])
            steps = re.findall(r"^  \d+\. (.+)$", output, re.MULTILINE)
            if "By hand, as " in output and not steps:
                return None  # Nothing is silent here, and a person has to look.
            if not steps:
                return f"no steps: {output[output.index('warning:'):]}"
            if "delete the copy that is not wanted" in output and "in guard.c" in output and self.guarded_once():
                return "status calls a second copy what is none"
            if "<those that belong to it" in output or "delete the copy that is not wanted" in output or "delete one of the two copies" in output or "different versions of the same" in output or "makes the same change as" in output:
                self.by_hand = True
                return None  # A person has to look. Nothing is lost meanwhile.
            for step in steps:
                if problem := self.step(step, output):
                    return problem
        return f"the warnings never end: {output[output.index('warning:'):]}"

    def follow_build(self) -> str | None:
        code, output = self.tool("build")
        for _ in range(12):
            if "LEFT OUT" not in output:
                return None if code == 0 else f"build failed: {output[-400:]}"
            if "build --resolve" not in output:
                return f"left out without steps: {output[-600:]}"
            code, output = self.tool("build", "--resolve")
            self.asked = self.settled = True
            while code and (folder := re.search(r"commit in (.+?), then run", output)):
                code, text = self.fork.bash(f"cd {shlex.quote(folder[1])} && {KEEP_BOTH} git commit -q --no-edit")
                if code:
                    return f"cannot settle: {text}"
                code, output = self.tool("build")
        return "a patch is left out again and again"

    def problem(self) -> str | None:
        fork = self.fork
        for kinds, most in ((self.CAREFUL, 12), (self.CARELESS, 1), (self.CAREFUL, 3), (self.CARELESS, 1), (self.CAREFUL, 3), (self.CARELESS, 1)):
            for _ in range(self.random.randint(min(most, 4) if most > 3 else 0, most)):
                getattr(self, self.random.choice(kinds))()
        self.do("git switch -q develop")
        if self.random.random() < 0.2:
            self.second_clone()
        self.random.choice([lambda: None] * 6 + [self.leave_edits, self.leave_a_conflict])()
        develop, anywhere = fork.marks("develop"), fork.marks_anywhere()
        if problem := self.follow_status():
            return problem
        if self.by_hand:
            return None
        fork.bash("git switch -q develop")
        if lost := develop - fork.marks("develop") - self.undone:
            return f"lost from develop: {lost}"
        if lost := anywhere - fork.marks_anywhere() - self.undone - fork.marks("upstream-mirror") - fork.marks("upstream/main"):
            return f"lost from every branch: {lost}"
        if "upstream mark" in fork.git("show", "develop:README.md"):
            return "develop has the README of upstream"
        if re.search("<those that belong to it|By hand, as ", fork.tool("status")[1]):
            return None
        if problem := self.follow_build():
            return problem
        # Whoever keeps both sides of a conflict can get two copies.
        for branch in ("develop", "candidate"):
            if not self.settled and self.doubled(branch):
                return f"{branch} has a block twice, and status said nothing"
        # Line 99 is where everything meets. If 'build --resolve' has asked about it, a person has seen what is in it.
        seen = set(re.findall(MARK, " ".join(re.findall(r"^line 99 .*", fork.git("show", "develop:shared.txt"), re.MULTILINE)))) if self.asked else set()
        if lost := fork.marks("develop") - fork.marks("candidate") - self.undone - seen:
            return f"a rebuild would lose {lost}, and status said nothing"
        return None


def fuzz(seed: int) -> tuple[int, str | None, list[str]]:
    run = Run(seed)
    try:
        return seed, run.problem(), run.log
    except Exception:  # noqa: BLE001  # A fault of this script or of the tests. The other forks go on.
        return seed, traceback.format_exc(), run.log
    finally:
        run.fork.doCleanups()


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("count", type=int, help="how many forks")
    parser.add_argument("--seed", type=int, default=random.randrange(10**6), help="the number of the first one")
    parser.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 3), help="how many at a time")
    parser.add_argument("-v", "--verbose", action="store_true", help="show what was done in every fork")
    args = parser.parse_args()
    kinds: dict[str, list[int]] = collections.defaultdict(list)
    with ProcessPoolExecutor(args.jobs, initializer=os.nice, initargs=(15,)) as pool:
        for seed, problem, log in pool.map(fuzz, range(args.seed, args.seed + args.count)):
            if args.verbose:
                print("\n".join([f"── {seed}", *log, f"── {problem or 'passed'}"]))
            if problem:
                kinds[re.sub(r"p?\d+|\b[0-9a-f]{7,}\b", "N", problem)[:300]].append(seed)
    for kind, seeds in sorted(kinds.items(), key=lambda item: -len(item[1])):
        print(f"{len(seeds)} forks, seeds {', '.join(map(str, seeds[:8]))}: {kind}")
    failed = sum(map(len, kinds.values()))
    print(f"{args.count - failed} of {args.count} forks passed, seeds {args.seed} to {args.seed + args.count - 1}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
