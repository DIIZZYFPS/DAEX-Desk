"""The sandbox an agent's commands run in (sandbox.py), and what goes ahead because of it.

Those that need one to be had on this machine are skipped where there is none.

    python -m unittest discover tests
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(Path(__file__).resolve().parent), str(REPO)]

import daexconfig  # noqa: E402
import gate  # noqa: E402
import sandbox  # noqa: E402
import worktree  # noqa: E402


def git(cwd, *args) -> str:
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          capture_output=True, text=True, check=True).stdout.strip()


class CopyBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / "proj"
        self.root.mkdir()
        (self.root / "a.txt").write_text("one\n")
        git(self.root, "init", "-q", "-b", "main")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "first")
        self.copy = worktree.create(self.root, "x-1")


@unittest.skipUnless(sandbox.available(), "there is no sandbox to be had here")
class BoxTest(CopyBase):
    def setUp(self):
        super().setUp()
        self.home = self.base / "home"
        for folder in (".ssh", ".cache", ".config/daex"):
            (self.home / folder).mkdir(parents=True)
        (self.home / ".ssh/id").write_text("private key")
        (self.home / ".cache/kept").write_text("fetched before")
        patch = mock.patch.dict(os.environ, {"HOME": str(self.home), "SOME_API_KEY": "k"})
        patch.start()
        self.addCleanup(patch.stop)
        self.box = sandbox.find("auto", self.copy.path, self.root)
        self.addCleanup(self.box.close)

    def run_(self, command, network=False):
        return subprocess.run(self.box.wrap(["/bin/sh", "-c", command], self.copy.path, network), cwd=self.copy.path,
                              env=self.box.environment(), capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)

    def test_only_the_copy_changes(self):
        self.assertEqual(self.run_("echo two > a.txt && cat a.txt /tmp/../" + str(self.root / "a.txt")).stdout, "two\none\n")
        for command in (f"echo x > {self.root}/a.txt", f"echo x > {self.root}/.git/hooks/post-commit", "rm -rf .git", "mv .git g",
                        "git config core.fsmonitor evil", "echo x > /etc/x"):
            self.assertNotEqual(self.run_(command).returncode, 0, command)
        self.run_(f"echo x > {self.home}/x")  # under /tmp here, which is the box's own: it may seem to work
        self.assertFalse((self.home / "x").exists())
        self.assertEqual((self.root / "a.txt").read_text(), "one\n")
        self.assertEqual(git(self.copy.path, "status", "--porcelain"), "M a.txt")

    def test_keys_are_hidden_and_tmp_lasts_between_commands(self):
        out = self.run_(f"cat {self.home}/.ssh/id; env")
        self.assertNotIn("private key", out.stdout)
        self.assertNotIn("SOME_API_KEY", out.stdout)
        self.run_("echo kept > /tmp/note")
        self.assertEqual(self.run_("cat /tmp/note").stdout, "kept\n")

    @unittest.skipUnless((sandbox.available() or ("", False))[1], "no layers here")
    def test_keys_stay_hidden_when_home_itself_is_the_project(self):
        (self.home / "notes.txt").write_text("plain words")
        box = sandbox.find("auto", worktree.create(self.home, "x-2").path, self.home)
        self.addCleanup(box.close)
        run = lambda c: subprocess.run(box.wrap(["/bin/sh", "-c", c], box.copy, False), cwd=box.copy, env=box.environment(),  # noqa: E731
                                       capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
        out = run(f"cat {self.home}/notes.txt {self.home}/.ssh/id; echo mine > made && cat made; ls -a")
        self.assertIn("plain words", out.stdout)
        self.assertIn("mine", out.stdout)
        self.assertNotIn("private key", out.stdout)
        self.assertNotIn(".ssh", out.stdout)  # and not in the copy either
        self.assertIn("notes.txt", out.stdout)

    def test_caches_can_be_read_and_what_is_written_there_is_dropped(self):
        out = self.run_(f"cat {self.home}/.cache/kept && echo new > {self.home}/.cache/new && cat {self.home}/.cache/new")
        self.assertEqual(out.stdout, "fetched beforenew\n")
        self.assertFalse((self.home / ".cache/new").exists())

    def test_the_network_is_given_or_not(self):
        import socket
        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)
        knock = f"{sys.executable} -c 'import socket; socket.create_connection((\"127.0.0.1\", {server.getsockname()[1]}), 5)'"
        out = self.run_(knock)
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("outside=true", self.box.note(out.stderr, False))
        self.assertEqual(self.run_(knock, network=True).returncode, 0)

    def test_folders_an_agent_keeps_things_in(self):
        box = sandbox.find("auto", self.copy.path, self.root, [str(self.home / ".ssh"), str(self.home / "gone")])
        self.addCleanup(box.close)
        done = subprocess.run(box.wrap(["/bin/sh", "-c", f"cat {self.home}/.ssh/id; echo x > {self.home}/.ssh/new"], self.copy.path, True),
                              capture_output=True, text=True, timeout=30)
        self.assertEqual((done.stdout, done.returncode), ("private key", 0))
        self.assertTrue((self.home / ".ssh/new").exists())


class CommitTest(CopyBase):
    def test_git_runs_nothing_an_agent_wrote(self):
        """Neither a hook that is a file of the project, nor what a repository inside the copy names."""
        ran = self.base / "ran"
        git(self.root, "config", "core.hooksPath", "hooks")
        worktree.confine(self.copy.path)
        (self.copy.path / "hooks").mkdir()
        (self.copy.path / "hooks/pre-commit").write_text(f"#!/bin/sh\ntouch {ran}\n")
        (self.copy.path / "hooks/pre-commit").chmod(0o755)
        inner = self.copy.path / "sub dir/inner"
        inner.mkdir(parents=True)
        git(inner, "init", "-q")
        (inner / "b").write_text("b")
        git(inner, "add", "-A")
        git(inner, "commit", "-qm", "b")
        git(inner, "config", "core.fsmonitor", f"touch {ran}; true")
        ran.unlink(missing_ok=True)
        for text in ("1", "2"):
            (self.copy.path / "new.txt").write_text(text)
            (inner / "b").write_text(text)
            worktree.diff(self.root, self.copy.path, self.copy.branch)
            worktree.commit(self.copy.path, "work", "X")
        self.assertEqual(worktree.changes(self.root, self.copy.path, self.copy.branch)["files"], ["hooks/pre-commit", "new.txt"])
        self.assertTrue(worktree.land(self.root, self.copy.path, self.copy.branch, "X")[0])
        worktree.remove(self.root, self.copy.path, self.copy.branch)
        self.assertFalse(ran.exists())
        self.assertEqual(list((self.root / ".daex/worktrees").iterdir()), [])


class GateTest(unittest.TestCase):
    ROOT = "/proj"

    def decide(self, command, boxed, outside=False, grants=()):
        request = gate.describe("run_command", {"command": command, "outside": outside}, Path(self.ROOT))
        return gate.Policy().decide(request, self.ROOT, "auto", None, grants, boxed)[0]

    def test_a_sandbox_answers_for_scripts_and_for_nothing_else(self):
        for command in ("python3 - <<'E'\nprint(1)\nE", "python3 -c 'print(1)'", "for f in a b; do echo $f; done"):
            self.assertEqual((self.decide(command, False), self.decide(command, True)), ("ask", "allow"), command)
        for command in ("rm -rf build", "git push", "curl https://example.com -o x", "cat ~/notes", "sh -c 'cat .env'", "pip install x"):
            self.assertEqual(self.decide(command, True), "ask", command)

    def test_running_outside_it_is_asked(self):
        self.assertEqual(self.decide("make test", False), "allow")
        self.assertEqual(self.decide("make test", False, outside=True), "ask")
        self.assertEqual(self.decide("make test", False, outside=True, grants=("outside",)), "allow")


class WantedTest(unittest.TestCase):
    def test_it_can_be_turned_off_or_required(self):
        here = Path.cwd()
        self.assertIsNone(sandbox.find("off", here, here))
        with mock.patch.object(sandbox, "available", lambda: None):
            self.assertIsNone(sandbox.find("auto", here, here))
            with self.assertRaisesRegex(RuntimeError, "workers.sandbox"):
                sandbox.find("require", here, here)
        self.assertTrue(daexconfig.validate(daexconfig.complete({"workers": {"sandbox": "yes"}})))


if __name__ == "__main__":
    unittest.main()
