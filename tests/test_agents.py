"""Other agents as workers: the list of them, their copies of a project, what they ask leave
for, and a whole one in a real Portal, played by fake_acp.py.

    python -m unittest discover tests
"""

import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(Path(__file__).resolve().parent), str(REPO)]

import acp_worker  # noqa: E402
import agents  # noqa: E402
import daexconfig  # noqa: E402
import gate  # noqa: E402
import sandbox  # noqa: E402
import worktree  # noqa: E402
from test_portal import PortalBase, PortalProcess  # noqa: E402
from test_protocol import CORE, of, reply  # noqa: E402


def git(cwd, *args) -> str:
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          capture_output=True, text=True, check=True).stdout.strip()


def repository(root: Path) -> None:
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "first")


class ListTest(unittest.TestCase):
    def test_known_ones_need_no_config_and_the_config_changes_and_adds(self):
        cfg = daexconfig.complete({"agents": {"antigravity": {"model": "m"}, "gemini": {"enabled": False},
                                              "mine": {"command": ["my-agent"], "env": {"K": "env:NOPE"}}}})
        self.assertEqual(daexconfig.validate(cfg), [])
        listed = agents.load(cfg)
        self.assertEqual(agents.find("AGY", listed).command, ["agy", "acp"])
        self.assertEqual(agents.find("antigravity", listed).model, "m")
        self.assertIsNone(agents.find("gemini", listed))
        mine = agents.find("mine", listed)
        self.assertFalse(mine.installed)
        self.assertNotIn("K", mine.environment())  # a key that is not there is not passed as text

    def test_daex_s_own_worker_is_the_configured_model_and_preferred_unless_told(self):
        cfg = daexconfig.complete({"providers": {"p": {"kind": "openai", "url": "http://h/v1"}},
                                   "models": {"main": {"provider": "p", "model": "big"}}, "agent": {"hands": ["read", "run"]}})
        self.assertEqual(daexconfig.validate(cfg), [])
        own = agents.find("local", agents.load(cfg))
        self.assertEqual((own.name, own.builtin, own.missing), ("daex", True, ""))
        self.assertEqual(daexconfig.model_for(cfg, "worker")["model"], "big")
        cfg["models"]["worker"] = {"provider": "p", "model": "small"}
        self.assertEqual(daexconfig.model_for(cfg, "worker")["model"], "small")
        self.assertEqual(agents.preferred(agents.load(cfg), cfg).name, "daex")
        cfg["agents"]["mine"], cfg["workers"]["prefer"] = {"command": [sys.executable]}, "mine"
        self.assertEqual(agents.preferred(agents.load(cfg), cfg).name, "mine")
        cfg["agent"]["hands"], cfg["workers"]["prefer"] = ["read"], "daex"  # setup's limit holds
        self.assertIn("only given reading", agents.find("daex", agents.load(cfg)).missing)
        self.assertNotEqual(agents.preferred(agents.load(cfg), cfg).name, "daex")

    def test_the_limit_is_the_users(self):
        self.assertEqual(agents.limit(daexconfig.complete({})), 3)
        self.assertEqual(agents.limit(daexconfig.complete({"workers": {"max": 200}})), 200)
        self.assertEqual(agents.limit(daexconfig.complete({"workers": {"max": 0}})), 0)
        self.assertTrue(daexconfig.validate(daexconfig.complete({"workers": {"max": -1}})))
        self.assertTrue(daexconfig.validate(daexconfig.complete({"agents": {"x": {"command": "agy acp"}}})))


class InstallTest(unittest.TestCase):
    """daex agent add, with a node and an npm that only pretend."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.bin = self.base / "nvm/bin"
        self.bin.mkdir(parents=True)
        self.script("node", "echo v${NODE_IS:-24.1.0}")
        # npm install --prefix DIR ... PACKAGE@VERSION
        self.script("npm", 'test -z "$NPM_FAILS" || { echo "no network" >&2; exit 1; }; for last; do :; done; v=${last##*@}; n=${last%@*}; '
                           'mkdir -p "$3/node_modules/.bin" "$3/node_modules/$n"; echo "{\\"version\\": \\"$v\\"}" > "$3/node_modules/$n/package.json"; '
                           'cp "$0" "$3/node_modules/.bin/codex-acp"')
        patch = mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(self.base / "data"), "PATH": f"{self.bin}:/usr/bin:/bin"})
        patch.start()
        self.addCleanup(patch.stop)

    def script(self, name, body):
        (self.bin / name).write_text(f"#!/bin/sh\n{body}\n")
        (self.bin / name).chmod(0o755)

    def codex(self):
        return agents.find("codex", agents.load(daexconfig.complete({})))

    def test_an_adapter_is_put_in_daex_s_own_folder_and_found_there(self):
        self.assertIn("daex agent add codex", self.codex().missing)
        agents.add(self.codex())
        with mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}):  # the Portal's, without nvm's folder
            spec = self.codex()
            self.assertEqual((spec.missing, spec.outdated), ("", False))
            path = spec.environment()["PATH"].split(os.pathsep)
            self.assertEqual(path[:2], ["/usr/bin", "/bin"])  # what the user has comes first
            self.assertIn(str(self.bin), path)  # the node that installed it
        (spec.folder / "node_modules/@agentclientprotocol/codex-acp/package.json").write_text('{"version": "0.0.1"}')
        self.assertTrue(self.codex().outdated)
        with mock.patch.dict(os.environ, {"NPM_FAILS": "1"}), self.assertRaisesRegex(agents.InstallError, "no network"):
            agents.add(self.codex())
        self.assertEqual(self.codex().version(), "0.0.1")  # the one that worked is still there
        agents.add(self.codex())
        self.assertFalse(self.codex().outdated)
        self.assertEqual([p.name for p in agents.home().iterdir()], ["codex"])
        self.assertTrue(agents.remove(self.codex()))
        self.assertTrue(self.codex().missing)

    def test_what_it_needs_is_said(self):
        with mock.patch.dict(os.environ, {"NODE_IS": "18.2.0"}), self.assertRaisesRegex(agents.InstallError, "22 or newer, and this is 18.2.0"):
            agents.add(self.codex())
        (self.bin / "npm").unlink()
        with mock.patch.dict(os.environ, {"PATH": str(self.bin)}), self.assertRaisesRegex(agents.InstallError, "nodejs.org"):
            agents.add(self.codex())
        with self.assertRaisesRegex(agents.InstallError, "not DAEX's to install"):
            agents.add(agents.find("opencode"))

    def test_the_claude_code_here_is_used_only_if_the_adapter_can_drive_it(self):
        spec = agents.find("claude", agents.load(daexconfig.complete({})))
        with mock.patch.dict(os.environ, {"PATH": f"{self.bin}:/bin"}):
            os.environ.pop("CLAUDE_CODE_EXECUTABLE", None)
            self.script("claude", "echo '2.1.99 (Claude Code)'")
            self.assertNotIn("CLAUDE_CODE_EXECUTABLE", spec.environment())
            self.script("claude", "echo '2.1.400 (Claude Code)'")
            self.assertEqual(spec.environment()["CLAUDE_CODE_EXECUTABLE"], str(self.bin / "claude"))

    def test_they_are_told_to_ask(self):
        """Both start in a mode of their own that judges for itself."""
        for name in ("claude", "codex"):
            self.assertEqual(set(agents.KNOWN[name]["modes"]), set(gate.MODES))
        self.assertEqual((agents.KNOWN["claude"]["modes"]["ask"], agents.KNOWN["codex"]["modes"]["ask"]), ("default", "read-only"))

    def test_checking_one_opens_a_session_and_says_how_to_sign_in(self):
        fake = [sys.executable, str(REPO / "tests/fake_acp.py")]
        spec = agents.AgentSpec("fake", "Fake", fake, env={"FAKE_STATE": str(self.base / "s.json")}, signin=["fake", "login"])
        self.assertEqual(asyncio.run(acp_worker.check(spec)), (True, "starts and is signed in"))
        self.assertFalse((self.base / "s.json").exists())  # nothing was asked of it
        spec.command = [*fake, "--signed-out"]
        good, text = asyncio.run(acp_worker.check(spec))
        self.assertFalse(good)
        self.assertIn("To sign in: fake login", text)


class LeaveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "proj/.daex/worktrees/w"
        self.root.mkdir(parents=True)

    def ask(self, **call):
        return gate.describe_agent(call, self.root)

    def test_reading_its_copy_needs_no_leave_and_reading_elsewhere_does(self):
        self.assertIsNone(self.ask(kind="read", title="Read", locations=[{"path": str(self.root / "a.py")}]))
        self.assertEqual(self.ask(kind="read", title="Read", locations=[{"path": "/etc/passwd"}]).risk, "sensitive")
        self.assertEqual(self.ask(kind="read", title="Read", locations=[{"path": str(self.root / ".env")}]).risk, "sensitive")
        self.assertEqual(self.ask(kind="read", title="Read something").risk, "sensitive")

    def test_commands_are_assessed_as_icarus_s_are(self):
        auto = lambda r: gate.Policy().decide(r, str(self.root), "auto")[0]  # noqa: E731
        for raw in ({"command": "python3 -m unittest"}, {"CommandLine": "python3 -m unittest"},
                    {"command": ["python3", "-m", "unittest"]}):
            request = self.ask(kind="execute", title="Run", rawInput=raw)
            self.assertEqual((request.tool, request.subject), ("run_command", "python3 -m unittest"))
            self.assertEqual(auto(request), "allow")
        self.assertEqual(auto(self.ask(kind="execute", title="Run", rawInput={"command": "git push"})), "ask")
        # Codex's way of sending each: what is run counts, and nothing is unwrapped that does more
        wrapped = self.ask(kind="execute", title="Run", rawInput={"command": "/usr/bin/bash -lc 'python3 -m unittest'"})
        self.assertEqual((wrapped.subject, auto(wrapped)), ("python3 -m unittest", "allow"))
        for command in ("bash -lc 'git push'", "bash -lc 'ls' && git push", "/tmp/bash -lc ls"):
            self.assertEqual(auto(self.ask(kind="execute", title="Run", rawInput={"command": command})), "ask", command)
        # its title is only the agent's word for it
        self.assertEqual(auto(self.ask(kind="execute", title="ls", rawInput={})), "ask")

    def test_edits_stay_in_the_copy(self):
        edit = lambda p: self.ask(kind="edit", title="Edit", content=[  # noqa: E731
            {"type": "diff", "path": str(p), "oldText": "a\n", "newText": "b\n"}])
        inside = edit(self.root / "a.py")
        self.assertEqual((inside.risk, inside.subject), ("write", "a.py"))
        self.assertIn("+b", inside.detail)
        bare = self.ask(kind="edit", title="Edit", content=[{"type": "diff", "path": str(self.root / "a.py"), "oldText": "a", "newText": "b"}])
        self.assertIn("-a\n+b\n", bare.detail)  # no line end in the file: still two lines here
        # the project the copy is of is outside the copy, though the copy lies in it
        self.assertEqual(edit(self.root.parents[2] / "a.py").risk, "sensitive")

    def test_rules_made_for_the_project_hold_in_its_copy(self):
        policy = gate.Policy(Path(self.tmp.name) / "approvals.json")
        request, project = self.ask(kind="execute", title="", rawInput={"command": "make test"}), "/proj"
        self.assertEqual(policy.decide(request, str(self.root), "ask", project)[0], "ask")
        policy.remember(request, project, "local")
        self.assertEqual(policy.decide(request, str(self.root), "ask", project)[0], "allow")
        self.assertEqual(policy.decide(request, str(self.root), "read", project)[0], "deny")


class WorktreeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve() / "proj"
        (self.root / "sub").mkdir(parents=True)
        (self.root / "a.txt").write_text("one\n")
        (self.root / "sub/b.txt").write_text("two\n")

    def test_a_folder_without_git_is_copied_and_only_what_changed_comes_back(self):
        (self.root / "node_modules").mkdir()
        (self.root / "crlf.txt").write_bytes(b"a\r\nb\r\n")
        (self.root / "old.txt").write_text("old\n")
        copy = worktree.create(self.root, "x-1")
        self.assertTrue(copy.plain)
        self.assertFalse((self.root / ".git").exists())
        self.assertFalse((copy.path / "node_modules").exists())
        self.assertIsNone(worktree.changes(self.root, copy.path, copy.branch))
        (copy.path / "a.txt").write_text("theirs\n")
        (copy.path / "crlf.txt").write_bytes(b"a\r\nc\r\n")
        (copy.path / "deep/er").mkdir(parents=True)
        (copy.path / "deep/er/né w.txt").write_text("new\n")
        (copy.path / "old.txt").unlink()
        (self.root / "sub/b.txt").write_text("mine\n")  # another file: no matter
        self.assertTrue(worktree.land(self.root, copy.path, copy.branch, "X")[0])
        self.assertEqual((self.root / "a.txt").read_text(), "theirs\n")
        self.assertEqual((self.root / "crlf.txt").read_bytes(), b"a\r\nc\r\n")
        self.assertEqual((self.root / "deep/er/né w.txt").read_text(), "new\n")
        self.assertFalse((self.root / "old.txt").exists())
        self.assertEqual((self.root / "sub/b.txt").read_text(), "mine\n")
        # more work on the same file, which the user has changed since: none of it lands
        (copy.path / "a.txt").write_text("theirs again\n")
        (copy.path / "c.txt").write_text("c\n")
        (self.root / "a.txt").write_text("mine\n")
        landed, why = worktree.land(self.root, copy.path, copy.branch, "X")
        self.assertFalse(landed)
        self.assertIn("a.txt changed in your folder", why)
        self.assertEqual((self.root / "a.txt").read_text(), "mine\n")
        self.assertFalse((self.root / "c.txt").exists())
        self.assertEqual(worktree.remove(self.root, copy.path, copy.branch), str(copy.path))  # not lost
        (self.root / "a.txt").write_text("theirs\n")
        self.assertTrue(worktree.land(self.root, copy.path, copy.branch, "X")[0])
        self.assertEqual(worktree.remove(self.root, copy.path, copy.branch), "")
        self.assertFalse(copy.path.exists())

    def test_a_repository_without_a_commit_and_a_folder_too_large(self):
        git(self.root, "init", "-q")
        copy = worktree.create(self.root, "x-1")
        self.assertTrue(copy.plain)
        self.assertEqual(git(self.root, "status", "--porcelain", "--", ".daex"), "")
        (self.root / "big").write_bytes(b"0" * 1_100_000)
        with self.assertRaisesRegex(worktree.WorktreeError, "workers.copyMB"):
            worktree.create(self.root, "x-2", copy_mb=1)
        self.assertFalse((self.root / ".daex/worktrees/x-2").exists())

    def test_work_lands_without_touching_what_is_not_committed(self):
        repository(self.root)
        (self.root / "a.txt").write_text("mine\n")
        copy = worktree.create(self.root, "x-1")
        self.assertEqual((copy.uncommitted, copy.branch), (1, "daex/x-1"))
        self.assertEqual((copy.path / "a.txt").read_text(), "one\n")
        self.assertEqual(git(self.root, "status", "--porcelain"), "M a.txt")  # .daex is not seen
        (copy.path / "new.txt").write_text("new\n")
        worktree.commit(copy.path, "add new", "X")
        self.assertEqual(worktree.changes(self.root, copy.path, copy.branch)["files"], ["new.txt"])
        git(self.root, "commit", "-q", "--allow-empty", "-m", "moved on")
        self.assertEqual(worktree.land(self.root, copy.path, copy.branch, "X")[0], True)
        self.assertEqual((self.root / "new.txt").read_text(), "new\n")
        self.assertEqual((self.root / "a.txt").read_text(), "mine\n")
        # the same file, changed in both: refused, and nothing is lost
        (copy.path / "a.txt").write_text("theirs\n")
        landed, why = worktree.land(self.root, copy.path, copy.branch, "X")
        self.assertFalse(landed)
        self.assertIn("a.txt", why)
        self.assertEqual((self.root / "a.txt").read_text(), "mine\n")
        # and deleting it keeps the branch, because it has work nobody has
        self.assertEqual(worktree.remove(self.root, copy.path, copy.branch), "daex/x-1")
        self.assertFalse(copy.path.exists())
        self.assertEqual(git(self.root, "show", "daex/x-1:a.txt"), "theirs")

    def test_a_conflict_is_left_on_the_branch(self):
        repository(self.root)
        copy = worktree.create(self.root, "x-1")
        (copy.path / "a.txt").write_text("theirs\n")
        (self.root / "a.txt").write_text("mine\n")
        git(self.root, "commit", "-qam", "mine")
        landed, why = worktree.land(self.root, copy.path, copy.branch, "X")
        self.assertFalse(landed)
        self.assertIn("conflicts with main", why)
        self.assertEqual((copy.path / "a.txt").read_text(), "theirs\n")

    def test_a_project_within_a_repository_and_a_copy_with_nothing_in_it(self):
        repository(self.root)
        copy = worktree.create(self.root / "sub", "x-1")
        self.assertEqual((copy.cwd / "b.txt").read_text(), "two\n")
        self.assertEqual(worktree.remove(self.root / "sub", copy.path, copy.branch), "")
        self.assertEqual(git(self.root, "branch", "--list", "daex/*"), "")


class WorkerTest(PortalBase):
    """The fake agent, in the Portal, as the TUI uses it."""

    def setUp(self):
        super().setUp()
        repository(self.root)
        base = Path(self.tmp.name)
        self.config = base / "config/daex/config.json"
        fake = [sys.executable, str(REPO / "tests/fake_acp.py")]
        cfg = daexconfig.load(self.config)
        cfg["agents"] = {"fake": {"title": "Fake", "command": fake, "modes": {"read": "look"},
                                  "env": {"FAKE_STATE": str(base / "fake.json"), "FAKE_KEY": "secret:fake"}},
                         "broken": {"title": "Broken", "command": [*fake, "--broken"], "env": {"FAKE_STATE": "x"}},
                         "absent": {"title": "Absent", "command": ["no-such-agent"]}}
        daexconfig.save(cfg, self.config)
        daexconfig.set_secret("fake", "k1")
        self.me = self.client(new=True, root=str(self.root))
        self.me.until(of("session.project")) if not self.me.hello["data"]["root"] else None

    def worker(self, task, mode="ask", **more):
        self.me.send("worker.start", agent="fake", task=task, mode=mode, **more)
        said = self.me.until(of("worker.status"))["data"]
        self.assertEqual(said["state"], "working", said)
        return self.client(session=said["session"], since=0), said

    def listed(self, session):
        rows = self.http("/v1/sessions", self.token)[1]["sessions"]
        return next((r for r in rows if r["session"] == session), None)

    def test_a_task_is_done_in_a_copy_and_lands_when_asked(self):
        self.assertIn("fake", [a["name"] for a in self.me.hello["data"]["agents"]])
        w, said = self.worker("write new.txt")
        self.assertEqual(w.hello["data"]["agent"]["title"], "Fake")
        final = w.until(of("message.final"))
        self.assertEqual(final["actor"], {"kind": "worker", "name": "Fake"})
        self.assertTrue(final["data"]["text"].startswith("Finished it."))
        self.assertEqual(final["data"]["changes"]["files"], ["new.txt"])
        kinds = [e["data"]["kind"] for e in w.events if e["type"] == "status"]
        self.assertIn("note", kinds)  # "Looking first." was said on the way, and is not the reply
        step = next(e["data"] for e in w.events if e["type"] == "status" and e["data"]["kind"] == "tool")
        self.assertEqual(step["text"], "editing new.txt")
        self.assertIn("+made", step["tool"]["output"])
        self.assertTrue(any("without asking" in e["data"].get("text", "") for e in w.events))
        row = self.listed(said["session"])
        self.assertEqual((row["surface"], row["agent"], row["title"]), ("worker", "fake", "write new.txt"))
        self.assertEqual(row["parent"], self.me.hello["data"]["session"])
        self.assertFalse((self.root / "new.txt").exists())
        w.send("worker.land")
        self.assertEqual(w.until(of("worker.status"))["data"]["state"], "landed")
        self.assertEqual((self.root / "new.txt").read_text(), "made\n")

    def test_a_folder_without_git_works_too(self):
        shutil.rmtree(self.root / ".git")
        w, said = self.worker("write new.txt")
        self.assertIn("not under git", said["text"])
        self.assertEqual(w.until(of("message.final"))["data"]["changes"]["files"], ["new.txt"])
        w.send("worker.land")
        self.assertEqual(w.until(of("worker.status"))["data"]["state"], "landed")
        self.assertEqual((self.root / "new.txt").read_text(), "made\n")
        self.assertFalse((self.root / ".git").exists())

    def test_what_it_asks_goes_to_the_user_and_modes_hold(self):
        w, _ = self.worker("ask-write a.txt")
        asked = w.until(of("approval.request"))["data"]
        self.assertEqual((asked["summary"], asked["risk"]), ("edit a.txt", "write"))
        w.send("approval.decision", id=asked["id"], decision="deny")
        self.assertNotIn("changes", w.until(of("message.final"))["data"])
        w.send("mode.set", mode="auto")
        w.until(of("session.mode"))
        w.send("message.user", text="ask-write b.txt")
        self.assertEqual(w.until(of("message.final"))["data"]["changes"]["files"], ["b.txt"])
        w.send("message.user", text="run git push")
        asked = w.until(of("approval.request"))["data"]
        self.assertEqual(asked["risk"], "sensitive")
        w.send("mode.set", mode="read")  # settles it
        self.assertIn("not allowed", w.until(of("message.final"))["data"]["text"])

    def test_in_read_only_a_plan_is_the_answer(self):
        w, _ = self.worker("plan", mode="read")
        said = w.until(of("message.final"))["data"]
        self.assertIn("# Change one line", said["text"])
        self.assertIn("a plan only", said["text"])
        self.assertNotIn("changes", said)
        w.send("mode.set", mode="ask")
        w.until(of("session.mode"))
        w.send("message.user", text="plan")
        asked = w.until(of("approval.request"))["data"]
        w.send("approval.decision", id=asked["id"], decision="deny")
        self.assertIn("something it asked for was refused", w.until(of("error"))["data"]["message"])

    # ---- Icarus hands it out ----
    def ask(self, text, *script, mode="auto"):
        self.model.script[:] = script
        self.me.send("mode.set", mode=mode)
        self.me.until(of("session.mode"))
        self.me.send("message.user", text=text)

    def tool(self, name):
        return self.me.until(lambda e: e["type"] == "status" and (e["data"].get("tool") or {}).get("name") == name)["data"]["tool"]["output"]

    def channel(self):
        db = sqlite3.connect(self.db)
        try:
            rows = db.execute("SELECT body FROM events WHERE stream = ? ORDER BY id", (f"project:{self.root.resolve()}",)).fetchall()
        finally:
            db.close()
        out = [json.loads(r[0]) for r in rows]
        for event in out:
            CORE.validate(event)
        return [(e["data"]["kind"], e["data"]["from"]["name"].split("-")[0], e["data"]["to"]["name"].split("-")[0]) for e in out]

    def test_icarus_hands_out_work_hears_back_and_lands_it_when_allowed(self):
        self.ask("make it", reply("", [("delegate", {"agent": "fake", "title": " Make the\nnew file ", "task": "write new.txt"})]), reply("Fake is on it."),
                 reply("Fake made new.txt."))
        started = self.tool("delegate")
        self.assertIn("Started fake-", started)
        name = started.split()[1].rstrip(".")
        row = next(r for r in self.http("/v1/sessions", self.token)[1]["sessions"] if r["name"] == name)
        self.assertEqual(row["title"], "Make the new file")  # by his words for it, not by how the task begins
        told = self.me.until(of("team.report"))["data"]
        self.assertEqual((told["messages"][0]["name"], told["messages"][0]["kind"]), (name, "done"))
        self.assertEqual(self.me.until(of("message.final", turn=told["turn"]))["data"]["text"], "Fake made new.txt.")
        heard = self.model.requests[-1]["messages"][-1]["content"]
        self.assertIn("Not from the user", heard)
        self.assertIn("Files changed in its copy: new.txt", heard)
        self.assertEqual(self.channel(), [("handoff", "icarus", "fake"), ("done", "fake", "icarus"), ("note", "icarus", "user")])
        # landing is asked even in auto, with the change itself to approve from
        self.ask("land it", reply("", [("land_worker", {"worker": name})]), reply("It is in."))
        asked = self.me.until(of("approval.request"))["data"]
        self.assertEqual(asked["risk"], "sensitive")
        self.assertIn("+made", asked["detail"])
        self.assertFalse((self.root / "new.txt").exists())
        self.me.send("approval.decision", id=asked["id"], decision="approve")
        self.assertIn("Landed on main", self.tool("land_worker"))
        self.assertTrue((self.root / "new.txt").exists())

    def test_handing_out_is_asked_first_and_refused_in_read_only(self):
        call = ("delegate", {"agent": "fake", "task": "write new.txt"})
        self.ask("go", reply("", [call]), reply("Not done."), mode="ask")
        asked = self.me.until(of("approval.request"))["data"]
        self.assertEqual(asked["summary"], "hand a task to fake: write new.txt")
        self.me.send("approval.decision", id=asked["id"], decision="deny")
        self.assertIn("denied", self.tool("delegate"))
        self.me.until(of("message.final"))
        self.ask("go", reply("", [call]), reply("Not done."), mode="read")
        self.assertIn("read-only", self.tool("delegate"))
        self.assertEqual(self.channel(), [])

    def test_one_that_fails_is_reported_and_one_at_work_can_be_told_more_and_stopped(self):
        self.ask("go", reply("", [("delegate", {"agent": "fake", "task": "die"})]), reply("On it."), reply("It died."))
        told = self.me.until(of("team.report"))["data"]["messages"][0]
        self.assertEqual(told["kind"], "blocked")
        self.assertIn("out of luck", told["text"])
        self.me.until(of("message.final", text="It died."))
        self.ask("again", reply("", [("message_worker", {"worker": told["name"], "text": "slow"})]), reply("On it."))
        self.assertIn("is on it", self.tool("message_worker"))
        self.me.until(of("message.final"))
        self.ask("how is it", reply("", [("workers", {})]), reply("Searching."))
        self.assertRegex(self.tool("workers"), "working: ")
        self.me.until(of("message.final"))
        self.ask("stop it", reply("", [("stop_worker", {"worker": "fake"})]), reply("Stopped."), reply("(a report nobody needs)"))
        self.assertIn("told to stop", self.tool("stop_worker"))
        self.me.until(of("message.final", text="Stopped."))
        time.sleep(1.5)
        self.assertEqual(len(self.model.script), 1)  # he stopped it himself: no report of that
        self.assertEqual([k for k, *_ in self.channel()], ["handoff", "blocked", "note", "ask", "blocked"])

    def test_reports_wait_for_him_and_come_together(self):
        both = [("delegate", {"agent": "fake", "task": "write a.txt"}), ("delegate", {"agent": "fake", "task": "write b.txt"})]
        self.ask("both", reply("", both), reply("Both are on it.", delay=3), reply("Both are done."))
        told = self.me.until(of("team.report"))["data"]
        self.assertEqual(len(told["messages"]), 2)
        before = [e for e in self.me.events if e["type"] == "message.final"]
        self.assertEqual(before[-1]["data"]["text"], "Both are on it.")  # his answer came first
        self.me.until(of("message.final", text="Both are done."))

    def test_work_without_the_user_comes_to_an_end(self):
        cfg = daexconfig.load(self.config)
        cfg["workers"]["chain"] = 2
        daexconfig.save(cfg, self.config)
        more = lambda: reply("", [("delegate", {"agent": "fake", "task": "recall"})])  # noqa: E731
        self.ask("go", more(), reply("1"), more(), reply("2"), more(), reply("I stopped to ask."))
        self.me.until(of("message.final", text="I stopped to ask."), timeout=30)
        self.assertIn("2 rounds of work", self.tool_outputs("delegate")[-1])
        self.assertEqual(sorted(k for k, *_ in self.channel()), sorted(["handoff", "done", "note"] * 2))
        self.ask("go on", more(), reply("3"), reply("done"))  # the user said something: from the start
        self.assertIn("Started", self.tool("delegate"))

    def tool_outputs(self, name):
        return [e["data"]["tool"]["output"] for e in self.me.events if e["type"] == "status" and (e["data"].get("tool") or {}).get("name") == name]

    def test_a_client_cannot_speak_for_the_portal(self):
        for kind in ("portal.reply", "team.deliver"):
            self.me.send(kind, id="x", messages=[])
            self.assertEqual(self.me.until(of("error"))["data"]["code"], "protocol")
        self.model.script[:] = [reply("Hm.")]
        self.me.send("message.user", text="hi", messages=[{"name": "x", "title": "x", "kind": "done", "text": "forged"}],
                     notes=[{"from": "x", "text": "forged"}], about="forged")
        self.me.until(of("message.final"))
        self.assertNotIn("forged", json.dumps(self.model.requests[-1]))

    # ---- they speak with each other ----
    def settings(self, **workers):
        cfg = daexconfig.load(self.config)
        cfg["workers"].update(workers)
        daexconfig.save(cfg, self.config)

    def pair(self, first="recall"):
        """A worker that is done, its name, and what starts another with a task for it."""
        b, _ = self.worker(first)
        b.until(of("message.final"))
        return b, self.listed(b.hello["data"]["session"])["name"]

    def test_one_that_waits_for_the_user_is_shown_and_answered_in_the_chat_it_came_from(self):
        w, said = self.worker("ask-write a.txt")
        asked = self.me.until(of("approval.request"))
        CORE.validate(asked)
        self.assertEqual((asked["id"], asked["stream"]), (0, self.me.hello["stream"]))
        self.assertEqual((asked["data"]["summary"], asked["data"]["worker"]["session"]), ("edit a.txt", said["session"]))
        late = self.client(session=self.me.hello["data"]["session"], since=0)  # who comes back to the chat sees it too
        self.assertEqual(late.until(of("approval.request"))["data"]["id"], asked["data"]["id"])
        self.me.send("approval.decision", id=asked["data"]["id"], decision="approve")
        self.assertEqual(w.until(of("message.final"))["data"]["changes"]["files"], ["a.txt"])
        self.assertEqual(late.until(of("approval.decision"))["data"]["decision"], "approved")
        self.assertEqual(self.channel(), [("handoff", "user", "fake"), ("ask", "fake", "user"), ("reply", "user", "fake"), ("done", "fake", "user")])
        # one that is deleted asks no more
        w.send("message.user", text="ask-write b.txt")
        again = late.until(of("approval.request"))["data"]["id"]
        self.me.send("session.delete", session=said["session"])
        self.assertEqual(late.until(of("approval.decision", id=again))["data"]["decision"], "cancelled")

    def test_a_kind_is_allowed_for_the_team_until_the_mode_is_switched(self):
        self.ask("hi", reply("Hello."))
        one, _ = self.worker("run python3 -c 1", mode="auto")
        two, _ = self.worker("run python3 -c 1", mode="auto")
        asked = one.until(of("approval.request"))["data"]
        self.assertEqual(asked["kinds"]["ids"], ["scripts"])
        waits = two.until(of("approval.request"))["data"]["id"]
        self.me.send("approval.decision", id=asked["id"], decision="approve", scope="team")
        self.assertEqual(one.until(of("approval.decision"))["data"]["granted"]["scope"], "team")
        self.assertEqual(two.until(of("approval.decision", id=waits))["data"]["decision"], "approved")  # it waited for the same
        late, _ = self.worker("run python3 -c 1", mode="auto")  # one started afterwards
        self.assertIn("It ran.", late.until(of("message.final"))["data"]["text"])
        self.assertFalse(any(e["type"] == "approval.request" for e in late.events))
        late.send("message.user", text="run git push")
        self.assertNotIn("kinds", late.until(of("approval.request"))["data"])
        late.send("turn.control", action="stop")
        late.until(of("error"))
        self.me.send("mode.set", mode="ask")  # takes it all back
        late.until(of("session.mode", mode="ask"))
        late.send("message.user", text="run python3 -c 1")
        asked = late.until(lambda e: e["type"] == "approval.request" and "kinds" in e["data"])["data"]
        late.send("approval.decision", id=asked["id"], decision="approve", scope="agent")
        late.until(of("message.final"))
        late.send("message.user", text="run python3 -c 1")
        late.until(of("message.final"))
        self.assertEqual(sum(e["type"] == "approval.request" for e in late.events), 2)  # its own now
        one.send("message.user", text="run python3 -c 1")
        one.until(lambda e: e["type"] == "approval.request" and e["data"]["id"] != asked["id"] and e["id"] > 0 and e["data"]["turn"] == 2)

    def test_agents_follow_the_mode_of_their_chat_unless_given_their_own(self):
        follows, _ = self.worker("ask-write a.txt")
        alone, _ = self.worker("recall", mode="read")
        follows.until(of("approval.request"))
        alone.until(of("message.final"))
        self.me.send("mode.set", mode="auto")
        self.assertEqual(follows.until(of("message.final"))["data"]["changes"]["files"], ["a.txt"])  # the waiting one too
        alone.send("message.user", text="recall")
        self.assertIn("in mode look", alone.until(of("message.final"))["data"]["text"])
        self.assertFalse(any(e["type"] == "session.mode" for e in alone.events))
        alone.send("mode.set", mode="auto")  # the chat's: it follows from here on
        alone.until(of("session.mode", mode="auto"))
        self.me.send("mode.set", mode="ask")
        alone.until(of("session.mode", mode="ask"))

    def test_reading_a_page_goes_ahead_in_auto(self):
        w, _ = self.worker("fetch https://93.184.216.34/paper", mode="auto")
        self.assertIn("Read it.", w.until(of("message.final"))["data"]["text"])
        self.assertFalse(any(e["type"] == "approval.request" for e in w.events))
        w.send("message.user", text="fetch http://127.0.0.1:8795/v1/sessions")
        self.assertEqual(w.until(of("approval.request"))["data"]["kinds"]["ids"], ["local"])

    def test_why_one_could_not_finish_reaches_icarus(self):
        delay, cut = reply("")
        cut["choices"][0]["finish_reason"], cut["usage"]["completion_tokens"] = "length", 4096
        look = reply("", [("list_dir", {})])
        cfg = daexconfig.load(self.config)
        cfg["agent"]["hands"] = ["read", "write", "run"]
        daexconfig.save(cfg, self.config)
        self.me.close()
        self.me = self.client(root=str(self.root))
        his = [reply("", [("delegate", {"agent": "daex", "task": "write the plan"})]), reply("It is on it."), reply("It could not.")]
        its, model = [look, (delay, cut), (delay, cut), (delay, cut)], self.model

        class Script(list):  # both ask the same model, in any order: each gets its own lines
            def __bool__(self):
                return True

            def pop(self, _):
                return (its if "your own copy of the project" in model.requests[-1]["messages"][0]["content"] else his).pop(0)
        self.model.script = Script()
        self.me.send("mode.set", mode="auto")
        self.me.until(of("session.mode"))
        self.me.send("message.user", text="go")
        report = self.me.until(of("team.report"), timeout=30)["data"]["messages"][0]
        self.assertEqual(report["kind"], "blocked")
        self.assertIn("cut off at the most one reply may have", report["text"])
        self.me.until(of("message.final", text="It could not."))
        self.assertIn("cut off at the most", self.model.requests[-1]["messages"][-1]["content"])

    def test_a_decision_reaches_only_the_agents_of_its_own_chat(self):
        w, _ = self.worker("ask-write a.txt")
        asked = w.until(of("approval.request"))["data"]["id"]
        other = self.client(new=True, root=str(self.root))
        other.send("approval.decision", id=asked, decision="approve")
        self.assertEqual(other.until(of("error"))["data"]["code"], "conflict")
        self.assertFalse(any(e["type"] == "approval.decision" for e in w.events))

    def test_the_channel_is_followed_and_spoken_on(self):
        b, name = self.pair()
        self.me.send("team.open")
        opened = self.me.until(of("team.channel"))
        CORE.validate(opened)
        self.assertEqual(opened["data"]["last"], 2)
        said = [self.me.until(of("team.message"))["data"]["kind"] for _ in range(2)]
        self.assertEqual(said, ["handoff", "done"])
        self.me.send("team.say", to=name, text="recall")
        self.assertEqual(self.me.until(of("team.message"))["data"]["from"]["name"], "user")
        self.assertIn("2 prompts", self.me.until(of("team.message"))["data"]["text"])
        self.model.script[:] = [reply("All is well.")]
        self.me.send("team.say", to="icarus", text="how is it going?")
        self.assertEqual(self.me.until(of("message.user"))["data"]["text"], "how is it going?")  # it is in the chat too
        answer = self.me.until(of("team.message", kind="reply"))["data"]
        self.assertEqual((answer["from"]["name"], answer["text"]), ("icarus", "All is well."))
        self.assertIn(f"{name} (recall): done", self.model.requests[-1]["messages"][-1]["content"])  # he knows who is there
        self.me.send("team.say", to="nobody", text="hm")
        self.assertIn("no agent is called nobody", self.me.until(of("worker.status", state="failed"))["data"]["text"].lower())
        self.me.send("team.open", open=False)
        self.me.send("team.say", to=name, text="recall")
        b.until(of("message.user", text="recall"))
        b.until(of("message.final"))
        self.assertEqual(self.me.events[-1]["type"], "worker.status")  # nothing more of the channel

    def test_one_asks_another_and_goes_on_with_the_answer(self):
        b, name = self.pair()
        a, _ = self.worker(f"ask {name} recall please")
        final = a.until(of("message.final"))["data"]["text"]
        self.assertRegex(final, f"{name} answers: .*3 prompts")
        self.assertFalse(any(e["type"] == "approval.request" for e in a.events))  # these tools need no leave
        self.assertIn("another agent on this project, not from the user", b.until(of("message.user", turn=2))["data"]["text"])
        kinds = [k for k, *_ in self.channel()]
        self.assertEqual(kinds, ["handoff", "done", "handoff", "ask", "reply", "done"])
        # a note wakes nobody, and goes along with what it is told next
        a.send("message.user", text=f"note {name} the port is 81")
        self.assertIn("will read it", a.until(of("message.final"))["data"]["text"])
        time.sleep(0.5)
        self.assertEqual(self.listed(b.hello["data"]["session"])["busy"], 0)
        b.send("message.user", text="recall")
        echo = b.until(of("message.user", turn=3))["data"]["text"]
        self.assertEqual(echo, "recall")  # the record shows what the user wrote
        self.assertIn("the port is 81", b.until(of("message.final", turn=3))["data"]["text"])

    def test_an_answer_that_comes_late_is_told_in_a_turn_of_its_own(self):
        self.settings(wait=1)
        b, name = self.pair()
        a, _ = self.worker(f"ask {name} slowly recall")
        self.assertIn("No answer from", a.until(of("message.final"))["data"]["text"])
        told = a.until(of("message.user", turn=2), timeout=15)["data"]["text"]
        self.assertIn("3 prompts", told)
        self.assertIn("answer to what you asked it earlier", told)

    def test_messages_between_agents_come_to_an_end(self):
        self.settings(messages=2)
        b, name = self.pair()
        a, _ = self.worker(f"notes {name} one ONE two three")
        one, again, two, three = a.until(of("message.final"))["data"]["text"].split("\n")
        self.assertIn("will read it", one)
        self.assertIn("sent it just that", again)
        self.assertIn("will read it", two)
        self.assertIn("2 messages were sent", three)
        self.assertIn("no more are passed on", self.me.until(of("worker.status", state="paused"))["data"]["text"])
        a.send("message.user", text=f"notes {name} four")  # the user spoke: counted anew
        self.assertIn("will read it", a.until(of("message.final"))["data"]["text"])
        self.settings(talk=False)
        a.send("message.user", text=f"notes {name} five")
        self.assertIn("without messages", a.until(of("message.final"))["data"]["text"])

    def test_one_asks_icarus_and_he_answers(self):
        self.ask("go", reply("", [("delegate", {"agent": "fake", "task": "ask icarus which port?"})]), reply("On it."),
                 reply("", [("message_worker", {"worker": "fake", "text": "Port 81."})]), reply("I told it 81."), reply("It is done."))
        self.me.until(of("message.final", text="On it."))
        asked = self.me.until(of("team.report"))["data"]["messages"][0]
        self.assertEqual((asked["kind"], asked["text"]), ("ask", "which port?"))
        self.assertIn("has your answer", self.tool("message_worker"))
        done = self.me.until(of("team.report"))["data"]["messages"][0]
        self.assertEqual((done["kind"], done["text"]), ("done", "Looking first.icarus answers: Port 81."))

    # ---- what they may use ----
    def listed_chat(self):
        return self.listed(self.me.hello["data"]["session"])

    def test_what_agents_use_is_counted_and_more_is_asked_for(self):
        self.settings(budget="2 turns, $50")
        first = reply("", [("delegate", {"agent": "fake", "task": "recall"})])
        self.ask("go", first, reply("1"), first, reply("2"), first, reply("It is held back."), first, reply("3"), reply("All done."))
        card = self.me.until(of("approval.request"), timeout=30)
        CORE.validate(card)
        self.assertEqual((card["data"]["tool"], card["data"]["turn"]), ("budget", None))
        self.assertIn("2 turns of 2 turns", card["data"]["summary"])
        self.assertIn("$1.50 of $50.00", card["data"]["summary"])
        self.me.until(of("message.final", text="It is held back."))
        self.assertIn("budget is used up", self.tool_outputs("delegate")[-1])
        row = self.listed_chat()
        self.assertIn("1000 tokens", row["used"])  # what was read from a cache is not counted
        self.assertIn("2 turns of 2 turns", row["budget"])
        chat = self.me.hello["data"]["session"]
        for asked in (chat, next(s["session"] for s in self.http("/v1/sessions", self.token)[1]["sessions"] if s["parent"] == chat)):  # from an agent's session: its chat's
            use = self.http(f"/v1/usage?session={asked}", self.token)[1]
            self.assertEqual((use["used"], use["budget"]), (row["used"], row["budget"]))
            self.assertEqual([a["used"].split(",")[0] for a in use["agents"]], ["1 turn", "1 turn"])
            self.assertEqual(use["chat"], use["today"])  # the only one here that counts its own tokens
        w, _ = self.worker("recall")  # what the user starts is never held back
        w.until(of("message.final"))
        self.assertEqual(sum(e["type"] == "approval.request" for e in self.me.events), 1)  # asked once
        self.me.send("approval.decision", id=card["data"]["id"], decision="approve")
        self.assertEqual(self.me.until(of("approval.decision"))["data"]["decision"], "approved")
        self.me.until(of("message.final", text="All done."), timeout=30)  # he went on by himself
        self.assertIn("4 turns of 5 turns", self.listed_chat()["budget"])

    def test_no_more_means_no_more_until_the_user_sets_another_budget(self):
        self.me.send("budget.set", limit="nonsense")
        self.assertIn("is not a limit", self.me.until(of("worker.status", state="budget"))["data"]["text"])
        self.me.send("budget.set", limit="1 turn, 5k tokens")
        self.assertIn("may use 1 turn, 5000 tokens", self.me.until(of("worker.status", state="budget"))["data"]["text"])
        first = reply("", [("delegate", {"agent": "fake", "task": "recall"})])
        self.ask("go", first, reply("1"), reply("Reported."))
        card = self.me.until(of("approval.request"))["data"]
        self.me.until(of("message.final", text="Reported."))
        self.me.send("approval.decision", id=card["id"], decision="deny")
        self.me.until(of("approval.decision"))
        gone = len([e for e in self.me.events if e["type"] == "approval.request"])
        self.ask("again", first, reply("Held."))  # the user spoke: he may ask anew
        self.me.until(of("message.final", text="Held."))
        self.assertEqual(len([e for e in self.me.events if e["type"] == "approval.request"]), gone + 1)
        self.me.send("budget.set", limit="off")
        self.model.script[:] = [first, reply("On it."), reply("Done.")]
        self.assertIn("No limit", self.me.until(of("worker.status", state="budget"))["data"]["text"])
        self.me.until(of("message.final", text="Done."), timeout=30)
        self.me.send("budget.set")
        self.assertIn("2 turns", self.me.until(of("worker.status", state="budget"))["data"]["text"])

    def test_deleting_an_agent_does_not_give_back_what_it_used(self):
        w, said = self.worker("recall")
        w.until(of("message.final"))
        time.sleep(0.3)
        before = self.listed_chat()["used"]
        self.me.send("session.delete", session=said["session"])
        time.sleep(1)
        self.assertEqual(self.listed_chat()["used"], before)
        self.assertIsNone(self.listed(said["session"]))

    # ---- leads ----
    def scripts(self, his, its):
        """Icarus and a lead ask the same model, in any order: each gets its own lines."""
        model = self.model

        class Script(list):
            def __bool__(self):
                return True

            def pop(self, _):
                lines = its if "the lead for a part of this project" in model.requests[-1]["messages"][0]["content"] else his
                return lines.pop(0) if lines else reply("Nothing more.")
        self.model.script = Script()

    def assign(self, his, its, mode="auto"):
        self.me.send("mode.set", mode=mode)
        self.me.until(of("session.mode"))
        self.scripts([reply("", [("assign_lead", {"lead": "Back End", "title": "The whole feature", "task": "build it"})]), reply("The lead has it."), *his], its)
        self.me.send("message.user", text="go")
        self.me.until(of("message.final", text="The lead has it."))

    def row(self, name):
        return next(r for r in self.http("/v1/sessions", self.token)[1]["sessions"] if r["name"].startswith(name))

    def test_a_lead_hands_out_the_parts_reports_once_and_remembers(self):
        part = lambda t: ("delegate", {"agent": "fake", "task": t})  # noqa: E731
        self.assign([reply("The feature is built.")],
                    [reply("", [part("write a.txt"), part("write b.txt")]), reply("Two parts are out."),
                     reply("", [("remember", {"text": "b needs a first", "files": ["a.txt"]})]), reply("Built: a and b."), reply("Built: a and b."),
                     reply("Built: a and b.")])
        told = self.me.until(of("team.report"), timeout=30)["data"]["messages"]
        self.assertEqual([(m["name"], m["title"], m["kind"], m["text"]) for m in told], [("back-end", "back-end (lead)", "done", "Built: a and b.")])
        self.me.until(of("message.final", text="The feature is built."))
        time.sleep(0.5)
        self.assertEqual(sum(e["type"] == "team.report" for e in self.me.events), 1)  # not of the parts, nor of "two parts are out"
        lead = self.row("back-end")
        self.assertEqual((lead["role"], lead["parent"]), ("lead", self.me.hello["data"]["session"]))
        self.assertEqual(lead["title"], "The whole feature")
        workers = [r for r in self.http("/v1/sessions", self.token)[1]["sessions"] if r["parent"] == lead["session"]]
        self.assertEqual({w["title"] for w in workers}, {"write a.txt", "write b.txt"})
        first = next(r for r in self.model.requests if "the lead for a part" in r["messages"][0]["content"])
        names = {t["function"]["name"] for t in first["tools"]}
        self.assertLessEqual({"read_file", "delegate", "remember", "project_memory", "team_send"}, names)
        self.assertFalse({"write_file", "run_command", "assign_lead", "open_project"} & names)
        self.assertEqual(git(self.root, "status", "--porcelain"), "")  # its memory is not git's business
        # what lands is remembered too, and a later chat starts with all of it
        w = self.client(session=next(w["session"] for w in workers if w["title"] == "write a.txt"), since=0)
        w.send("worker.land")
        self.assertEqual(w.until(of("worker.status"))["data"]["state"], "landed")
        (self.root / "a.txt").write_text("changed\n")
        self.me.close()
        self.me = self.client(new=True, root=str(self.root))
        self.assign([], [reply("Nothing to do.")])
        self.me.until(of("worker.status", state="working")) if not any(e["type"] == "worker.status" for e in self.me.events) else None
        time.sleep(1)
        system = self.model.requests[-1]["messages"][0]["content"]
        self.assertIn("b needs a first", json.dumps([r["messages"][0]["content"] for r in self.model.requests[-4:]]))
        self.assertTrue(any("a.txt (changed since)" in r["messages"][0]["content"] for r in self.model.requests[-4:]), system[-600:])

    def test_what_a_lead_s_worker_asks_is_answered_in_the_chat_and_modes_reach_it(self):
        self.assign([reply("ok"), reply("ok")], [reply("", [("delegate", {"agent": "fake", "task": "run git push"})]), reply("It is out."), reply("Pushed."), reply("x")])
        asked = self.me.until(of("approval.request"), timeout=30)["data"]
        self.assertEqual((asked["tool"], asked["worker"]["title"]), ("run_command", "Fake"))
        late = self.client(session=self.me.hello["data"]["session"], since=0)
        self.assertEqual(late.until(of("approval.request"))["data"]["id"], asked["id"])
        self.me.send("approval.decision", id=asked["id"], decision="deny")
        self.assertEqual(self.me.until(of("approval.decision", id=asked["id"]))["data"]["decision"], "denied")
        self.me.until(of("team.report"), timeout=30)
        self.me.send("mode.set", mode="read")
        time.sleep(1)
        self.assertEqual({r["mode"] for r in self.http("/v1/sessions", self.token)[1]["sessions"] if r["agent"]}, {"read"})

    def test_a_lead_on_a_budget_goes_on_when_the_user_says_so_and_outlives_nothing_it_started(self):
        self.settings(budget="3 turns")  # the lead's own turns count as well
        part = lambda: reply("", [("delegate", {"agent": "fake", "task": "recall"})])  # noqa: E731
        self.assign([reply("Finished.")], [part(), reply("One is out."), part(), reply("Held back."), part(), reply("Out again."), reply("All done.")])
        card = self.me.until(of("approval.request"), timeout=30)["data"]
        time.sleep(1)
        self.assertFalse(any(e["type"] == "team.report" for e in self.me.events))  # it is not done, and that is not said
        self.me.send("approval.decision", id=card["id"], decision="approve")
        self.assertEqual(self.me.until(of("team.report"), timeout=30)["data"]["messages"][0]["text"], "All done.")
        lead = self.row("back-end")
        self.me.send("session.delete", session=lead["session"])
        time.sleep(1)
        rows = self.http("/v1/sessions", self.token)[1]["sessions"]
        self.assertEqual({r["parent"] for r in rows if r["agent"]}, {self.me.hello["data"]["session"]})

    def test_the_user_starts_one_and_names_are_checked(self):
        self.scripts([], [reply("Looked.")])
        self.me.send("worker.start", lead="docs", task="look around")
        said = self.me.until(of("worker.status"))["data"]
        self.assertEqual((said["state"], said["agent"]), ("working", "lead"))
        lead = self.client(session=said["session"], since=0)
        self.assertEqual(lead.hello["data"]["agent"]["title"], "docs (lead)")
        self.assertEqual(lead.until(of("message.final"))["data"]["text"], "Looked.")
        lead.send("worker.land")
        self.assertIn("changes nothing itself", lead.until(of("worker.status"))["data"]["text"])
        for name, why in (("fake", "an agent's name"), ("icarus", "needs a name"), ("!!", "needs a name")):
            self.me.send("worker.start", lead=name, task="x")
            self.assertIn(why, self.me.until(of("worker.status", state="failed"))["data"]["text"])

    # ---- DAEX's own worker ----
    def own(self, task, *script, mode="auto", hands=("read", "write", "run"), **workers):
        cfg = daexconfig.load(self.config)
        cfg["agent"]["hands"] = list(hands)
        cfg["workers"].update(workers)
        daexconfig.save(cfg, self.config)
        self.me.close()
        self.me = self.client(root=str(self.root))
        self.model.script[:] = script
        self.me.send("worker.start", agent="daex", task=task, mode=mode)
        said = self.me.until(of("worker.status"), timeout=30)["data"]
        return said if not said["session"] else self.client(since=0, session=said["session"])

    def test_daex_s_own_worker_asks_another_too(self):
        w = self.own("ask around", reply("", [("team", {})]), reply("", [("team_send", {"to": "icarus", "kind": "note", "text": "hello"})]), reply("Asked."))
        self.assertEqual(w.until(of("message.final"))["data"]["text"], "Asked.")
        out = [e["data"]["tool"]["output"] for e in w.events if e["type"] == "status" and e["data"]["kind"] == "tool"]
        self.assertIn("You are daex-", out[0])
        self.assertIn("icarus will read it", out[1])
        self.assertIn("team_send", self.model.requests[-1]["messages"][0]["content"])

    def test_the_configured_model_works_in_a_copy_and_icarus_only_looks_and_hands_out(self):
        w = self.own("make new.txt", reply("", [("write_file", {"path": "new.txt", "content": "x\n"})]),
                     reply("", [("run_command", {"command": "ls new.txt"})]), reply("Made it."))
        final = w.until(of("message.final"))["data"]
        self.assertEqual(final["changes"]["files"], ["new.txt"])
        self.assertTrue(final["text"].startswith("Made it."))
        self.assertFalse((self.root / "new.txt").exists())
        hello = w.events[0]["data"]
        self.assertEqual((hello["agent"]["name"], hello["root"]), ("daex", str(self.root.resolve())))
        first = self.model.requests[-3]
        names = {t["function"]["name"] for t in first["tools"]}
        self.assertLessEqual({"read_file", "write_file", "edit_file", "run_command"}, names)
        self.assertFalse({"delegate", "open_project", "web_search", "land_worker"} & names)
        self.assertIn("your own copy of the project", first["messages"][0]["content"])
        w.send("project.open", project=None)
        self.assertIn("stays with its copy", w.until(of("error"))["data"]["message"])
        w.send("worker.land")
        self.assertEqual(w.until(of("worker.status"))["data"]["state"], "landed")
        self.assertEqual((self.root / "new.txt").read_text(), "x\n")
        self.ask("hi", reply("Hello."))
        self.me.until(of("message.final", text="Hello."))
        names = {t["function"]["name"] for t in self.model.requests[-1]["tools"]}
        self.assertLessEqual({"read_file", "delegate", "web_search", "web_read"}, names)
        self.assertFalse({"write_file", "edit_file", "run_command"} & names)
        self.assertIn("Use daex unless", self.model.requests[-1]["messages"][0]["content"])

    def test_it_asks_as_icarus_did_and_always_holds_for_the_project(self):
        write = lambda n: reply("", [("write_file", {"path": "a.txt", "content": n})])  # noqa: E731
        w = self.own("go", write("1"), reply("ok"), write("2"), reply("ok"), mode="ask")
        asked = w.until(of("approval.request"))["data"]
        self.assertEqual(asked["project"], str(self.root.resolve()))
        w.send("approval.decision", id=asked["id"], decision="approve", always=True)
        self.assertTrue(w.until(of("approval.decision"))["data"]["always"])
        w.until(of("message.final"))
        rules = json.loads((self.config.parent / "approvals.json").read_text())["allow"]
        self.assertEqual(rules[0]["root"], str(self.root.resolve()))  # not its copy, which goes away
        w.send("message.user", text="again")
        self.assertIn("changes", w.until(of("message.final"))["data"])
        self.assertEqual(sum(e["type"] == "approval.request" for e in w.events), 1)

    def test_one_that_is_stopped_knows_its_copy_changed_and_steps_have_a_limit(self):
        w = self.own("go", reply("", [("write_file", {"path": "half.txt", "content": "x"})]), reply("never", delay=20), maxTurns=2)
        w.until(lambda e: e["type"] == "status" and (e["data"].get("tool") or {}).get("name") == "write_file")
        w.send("turn.control", action="stop")
        self.assertIn("still in its copy", w.until(of("error"))["data"]["message"])
        look = reply("", [("list_dir", {})])
        self.model.script[:] = [look, look, reply("Half done.")]
        w.send("message.user", text="go on")
        final = w.until(of("message.final"))["data"]
        self.assertIn("cut off before I finished", json.dumps(self.model.requests[-1]["messages"]))
        self.assertEqual((final["done"], final["reason"], final["changes"]["files"]), (False, "max_turns", ["half.txt"]))

    @unittest.skipUnless(sandbox.available(), "there is no sandbox to be had here")
    def test_scripts_go_ahead_in_the_sandbox_and_leaving_it_is_asked(self):
        script = "python3 - <<'E'\nimport os\nopen('made.txt', 'w').write('x')\nopen(os.path.join(os.pardir, os.pardir, os.pardir, 'out.txt'), 'w')\nE"
        run = lambda c, **more: reply("", [("run_command", {"command": c, **more})])  # noqa: E731
        w = self.own("go", run(script), run(f"touch {self.root}/out.txt"), run(f"touch {self.root}/out.txt", outside=True), reply("Done."))
        asked = [w.until(of("approval.request"))["data"]]  # a path outside, named: asked, though the sandbox would hold it
        self.assertEqual(sum(e["type"] == "approval.request" for e in w.events), 1)
        out = [e["data"] for e in w.events if e["type"] == "status"]
        self.assertTrue(any("auto, in its sandbox: run" in e["text"] for e in out))
        first = next(e["tool"]["output"] for e in out if e.get("tool"))
        self.assertIn("Read-only file system", first)
        self.assertIn("outside=true", first)
        w.send("approval.decision", id=asked[0]["id"], decision="deny")
        asked.append(w.until(of("approval.request"))["data"])
        self.assertIn("outside its sandbox", asked[1]["summary"])
        self.assertFalse((self.root / "out.txt").exists())
        w.send("approval.decision", id=asked[1]["id"], decision="approve")
        self.assertEqual(w.until(of("message.final"))["data"]["changes"]["files"], ["made.txt"])
        self.assertTrue((self.root / "out.txt").exists())  # what the user approves runs as they saw it

    @unittest.skipUnless(sandbox.available(), "there is no sandbox to be had here")
    def test_another_agent_is_held_to_its_copy_where_its_folders_are_named(self):
        keeps = Path(self.tmp.name) / "keeps"
        keeps.mkdir()
        cfg = daexconfig.load(self.config)
        cfg["agents"]["fake"].update(writes=[str(keeps)], env={**cfg["agents"]["fake"]["env"], "FAKE_STATE": str(keeps / "s.json")})
        daexconfig.save(cfg, self.config)
        w, _ = self.worker("write ../../../out.txt", mode="auto")
        time.sleep(2)
        self.assertFalse((self.root / "out.txt").exists())
        w.send("turn.control", action="stop")
        two, _ = self.worker("write in.txt")
        self.assertEqual(two.until(of("message.final"))["data"]["changes"]["files"], ["in.txt"])
        self.assertTrue((keeps / "s.json").exists())

    def test_it_has_no_more_hands_than_setup_gave(self):
        self.assertIn("only given reading", self.own("go", hands=("read",))["text"])

    def test_stop_then_go_on_and_a_restart_remembers(self):
        w, said = self.worker("slow", mode="read")
        w.until(lambda e: e["type"] == "status" and e["data"]["text"] == "a long search")
        self.assertEqual(self.listed(said["session"])["doing"], "a long search")
        w.send("turn.control", action="stop")
        self.assertEqual(w.until(of("error"))["data"]["code"], "stopped")
        w.send("message.user", text="recall")
        self.assertIn("2 prompts in mode look; env k1", w.until(of("message.final"))["data"]["text"])
        self.portal.stop()
        self.portal = PortalProcess(self.db)
        w = self.client(session=said["session"])
        self.assertEqual(w.hello["data"]["restored"], 1)
        w.send("message.user", text="recall")
        self.assertIn("3 prompts", w.until(of("message.final"))["data"]["text"])
        self.assertFalse(any("the past" in str(e) for e in w.events))

    def test_its_process_ending_is_said_and_the_next_question_starts_it_again(self):
        w, _ = self.worker("die")
        self.assertIn("out of luck", w.until(of("error"))["data"]["message"])
        time.sleep(1)
        w.send("message.user", text="write c.txt")
        self.assertTrue(w.until(of("message.final"))["data"]["done"])

    def test_refusals_leave_nothing_behind(self):
        for data, why in (({"agent": "nobody", "task": "x"}, "no agent called"), ({"agent": "absent", "task": "x"}, "not installed"),
                          ({"agent": "fake", "task": " "}, "needs a task"), ({"agent": "broken", "task": "x"}, "please sign in first")):
            self.me.send("worker.start", **data)
            said = self.me.until(of("worker.status"))["data"]
            self.assertEqual((said["state"], said["session"]), ("failed", None))
            self.assertIn(why, said["text"])
        self.assertEqual([r for r in self.http("/v1/sessions", self.token)[1]["sessions"] if r["agent"]], [])
        self.assertEqual(git(self.root, "branch", "--list", "daex/*"), "")

    def test_the_limit_and_deleting_one_at_work(self):
        cfg = daexconfig.load(self.config)
        cfg["workers"]["max"] = 1
        daexconfig.save(cfg, self.config)
        w, said = self.worker("write kept.txt slow")
        w.until(lambda e: e["type"] == "status" and e["data"]["text"] == "a long search")
        self.me.send("worker.start", agent="fake", task="another")
        self.assertIn("workers.max", self.me.until(of("worker.status"))["data"]["text"])
        self.me.send("session.delete", session=said["session"])
        branch, deadline = said["branch"], time.time() + 15
        while (self.root / ".daex/worktrees" / branch.removeprefix("daex/")).exists() and time.time() < deadline:
            time.sleep(0.2)
        self.assertIsNone(self.listed(said["session"]))
        self.assertEqual(git(self.root, "show", f"{branch}:kept.txt"), "made")  # not landed, so not lost



if __name__ == "__main__":
    unittest.main()
