"""The daex command (daexcli.py): config, doctor, and restarting the Portal, in folders and on
a port of the test's own.

    python -m unittest tests.test_cli
"""

import contextlib
import io
import json
import os
import socket
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(Path(__file__).resolve().parent), str(REPO)]

import daexcli  # noqa: E402
import daexconfig  # noqa: E402
from test_protocol import FakeModel, reply  # noqa: E402


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Sandbox:
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == "win32")
        self.base = Path(self.tmp.name)
        self._env = {k: os.environ.get(k) for k in ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "DAEX_PORTAL_PORT")}
        os.environ["XDG_CONFIG_HOME"] = str(self.base / "c")
        os.environ["XDG_STATE_HOME"] = str(self.base / "s")
        os.environ["DAEX_PORTAL_PORT"] = str(free_port())

    def tearDown(self):
        for k, v in self._env.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        self.tmp.cleanup()

    def daex(self, *argv, stdin_key=None) -> tuple[int, str]:
        out = io.StringIO()
        patch = mock.patch.object(daexcli, "_read_key", lambda name: stdin_key or "")
        with patch, contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = daexcli.main(list(argv))
        return code, out.getvalue()


class ConfigCommandTest(Sandbox, unittest.TestCase):
    def test_providers_keys_and_roles(self):
        code, out = self.daex("config", "provider", "add", "anthropic", "--model", "claude-sonnet-5-5",
                              stdin_key="sk-ant-xyz")
        self.assertEqual(code, 0, out)
        cfg = daexconfig.load()
        self.assertEqual(cfg["providers"]["anthropic"], {"kind": "anthropic", "key": "secret:anthropic"})
        self.assertEqual(cfg["models"]["main"], {"provider": "anthropic", "model": "claude-sonnet-5-5"})
        self.assertEqual(daexconfig.secrets(), {"anthropic": "sk-ant-xyz"})
        self.assertNotIn("sk-ant-xyz", daexconfig.config_file().read_text())
        code, out = self.daex("config", "provider", "add", "ollama", "--use", "memory")
        self.assertEqual(code, 0, out)
        self.assertEqual(daexconfig.load()["providers"]["ollama"]["url"], "http://127.0.0.1:11434/v1")
        code, out = self.daex("config", "provider", "add", "mystery")
        self.assertEqual(code, 1)
        self.assertIn("say what mystery is", out)
        # a provider that runs a role is not removed by accident
        code, out = self.daex("config", "provider", "remove", "anthropic")
        self.assertEqual(code, 1)
        self.assertIn("runs main", out)
        code, out = self.daex("config", "provider", "remove", "anthropic", "--force")
        self.assertEqual(code, 0, out)
        self.assertIsNone(daexconfig.load()["models"]["main"])
        self.assertEqual(daexconfig.secrets(), {})  # its key went with it
        code, out = self.daex("config", "show")
        self.assertIn("memory  (the server’s) on ollama", out)

    def test_gemini_login_status_and_logout(self):
        with mock.patch("providers.OpenAIProvider.models", lambda p: ["gemini-2.5-pro", "gemini-2.5-flash"]):
            code, out = self.daex("login", "gemini", "--status")
            self.assertEqual(code, 1)
            code, out = self.daex("login", "gemini", stdin_key="AIza-test-key")
            self.assertEqual(code, 0, out)
            self.assertIn("gemini-2.5-pro", out)
            self.assertEqual(daexconfig.secrets().get("gemini"), "AIza-test-key")
            cfg = daexconfig.load()
            self.assertEqual(cfg["providers"]["gemini"], {
                "kind": "openai",
                "url": "https://generativelanguage.googleapis.com/v1beta/openai",
                "key": "secret:gemini",
            })
            code, out = self.daex("login", "gemini", "--status", "--json")
            self.assertEqual(code, 0, out)
            status = json.loads(out)
            self.assertTrue(status["signedIn"])
            self.assertIn("gemini-2.5-pro", status["models"])
            code, out = self.daex("logout", "gemini")
            self.assertEqual(code, 0, out)
            self.assertNotIn("gemini", daexconfig.secrets())
            code, _ = self.daex("login", "gemini", "--status")
            self.assertEqual(code, 1)

    def test_set_refuses_what_would_break_the_config(self):
        self.assertEqual(self.daex("config", "set", "agent.maxTurns", "4")[0], 0)
        code, out = self.daex("config", "set", "agent.maxTurns", "0")
        self.assertEqual(code, 1)
        self.assertIn("not saved", out)
        self.assertEqual(daexconfig.load()["agent"]["maxTurns"], 4)
        self.assertEqual(self.daex("config", "get", "agent.maxTurns"), (0, "4\n"))
        self.assertEqual(self.daex("config", "set", "version", "3")[0], 1)

    def test_a_search_key_typed_in_the_tui_goes_to_the_secrets_too(self):
        code, out = self.daex("config", "set", "web.key", "tvly-typed-in-the-tui", "--json")
        self.assertEqual((code, json.loads(out)["moved"]), (0, "secret:tavily"))
        self.assertNotIn("tvly-typed", daexconfig.config_file().read_text())
        self.assertEqual(daexconfig.secrets(), {"tavily": "tvly-typed-in-the-tui"})

    def test_set_for_programs_answers_in_json_and_never_writes_a_key(self):
        code, out = self.daex("config", "set", "agent.maxTurns", "0", "--json")
        self.assertEqual((code, json.loads(out)), (1, {"ok": False, "problems": ["agent.maxTurns must be 1 or more"], "moved": None}))
        self.assertFalse(daexconfig.config_file().exists())  # nothing written
        self.daex("config", "set", "providers.far", '{"kind": "openai", "url": "https://x.invalid/v1"}', "--json")
        code, out = self.daex("config", "set", "providers.far.key", "sk-typed-in-the-tui", "--json")
        self.assertEqual(json.loads(out)["moved"], "secret:far")
        self.assertNotIn("sk-typed", daexconfig.config_file().read_text())
        self.assertEqual(daexconfig.secrets(), {"far": "sk-typed-in-the-tui"})
        self.assertEqual(daexconfig.load()["providers"]["far"]["key"], "secret:far")
        code, out = self.daex("config", "unset", "providers.far.key", "--json")
        self.assertTrue(json.loads(out)["ok"])
        self.assertEqual(json.loads(self.daex("config", "set", "version", "9", "--json")[1])["ok"], False)

    def test_migrate_keeps_a_backup(self):
        path = daexconfig.config_file()
        path.parent.mkdir(parents=True)
        v1 = {"you": "me", "endpoint": "http://127.0.0.1:8080/v1", "model": "m", "root": "/tmp"}
        path.write_text(json.dumps(v1))
        code, out = self.daex("config", "migrate")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads((path.parent / "config.v1.json.bak").read_text()), v1)
        self.assertEqual(json.loads(path.read_text())["version"], 2)
        self.assertIn("already", self.daex("config", "migrate")[1])

    def test_use_keeps_the_model_of_the_same_server(self):
        self.daex("config", "provider", "add", "local", "--kind", "openai", "--url", "http://127.0.0.1:8080/v1",
                  "--model", "qwen")
        self.daex("config", "set", "models.main.context", "8192")
        self.assertEqual(self.daex("config", "use", "local")[0], 0)
        self.assertEqual(daexconfig.load()["models"]["main"], {"provider": "local", "model": "qwen", "context": 8192})


    def test_the_models_on_offer_and_switching_only_to_one_that_is_there(self):
        local, hosted = FakeModel(), FakeModel()
        try:
            self.daex("config", "provider", "add", "local", "--kind", "openai", "--url", local.endpoint, "--model", "qwen")
            self.daex("config", "provider", "add", "other", "--kind", "openai", "--url", hosted.endpoint)
            self.daex("config", "provider", "add", "gone", "--kind", "openai", "--url", f"http://127.0.0.1:{free_port()}/v1")
            names = {local.endpoint: ["/models/Big-Model-Q4_K_XL-00001-of-00002.gguf", "hf.co/org/tiny:Q4"], hosted.endpoint: ["vendor/a", "vendor/b"]}
            with mock.patch("providers.OpenAIProvider.models", lambda p: names[p.url] if p.url in names else p._request("GET", p.url, None, {}, retries=0)):
                self.daex("config", "set", "models.main.model", "Big-Model-Q4_K_XL")
                self.daex("config", "set", "models.main.context", "8192")
                got = json.loads(self.daex("config", "models", "--json")[1])
                by = {p["provider"]: p for p in got["providers"]}
                self.assertEqual(by["local"]["models"], ["Big-Model-Q4_K_XL", "hf.co/org/tiny:Q4"])
                self.assertEqual((by["local"]["local"], by["gone"]["models"]), (True, []))
                self.assertIn("unreachable", by["gone"]["problem"])
                self.assertEqual(got["roles"]["main"], {"provider": "local", "model": "Big-Model-Q4_K_XL"})
                before = daexconfig.load()["models"]
                for provider, model in (("other", "vendor/z"), ("gone", "x"), ("nobody", "x")):
                    code, out = self.daex("config", "use", provider, model, "--json")
                    self.assertFalse(json.loads(out)["ok"], out)
                self.assertEqual(daexconfig.load()["models"], before)
                self.assertTrue(json.loads(self.daex("config", "use", "other", "vendor/b", "--role", "worker", "--json")[1])["ok"])
                self.assertEqual(daexconfig.load()["models"]["worker"], {"provider": "other", "model": "vendor/b"})
                self.assertTrue(json.loads(self.daex("config", "use", "main", "--role", "worker", "--json")[1])["ok"])
                self.assertIsNone(daexconfig.load()["models"]["worker"])
                self.assertTrue(json.loads(self.daex("config", "use", "local", "hf.co/org/tiny:Q4", "--json")[1])["ok"])
                self.assertEqual(daexconfig.load()["models"]["main"], {"provider": "local", "model": "hf.co/org/tiny:Q4", "context": 8192})
        finally:
            local.close()
            hosted.close()


class UpdateTest(unittest.TestCase):
    """daex update's pull: it moves only when nothing here can be lost, and goes back when asked."""

    def setUp(self):
        import subprocess
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                    "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": "/dev/null"}
        self.sh = lambda cwd, *cmd: subprocess.run(cmd, cwd=cwd, env=self.env, check=True, capture_output=True, text=True).stdout.strip()
        (base / "seed").mkdir()
        (base / "seed/a.txt").write_text("one\n")
        self.sh(base / "seed", "git", "init", "-q", "-b", "master")
        self.sh(base / "seed", "git", "add", "-A")
        self.sh(base / "seed", "git", "commit", "-qm", "base")
        self.sh(base, "git", "clone", "-q", "--bare", "seed", "origin.git")
        self.sh(base, "git", "clone", "-q", "origin.git", "mine")
        self.sh(base, "git", "clone", "-q", "origin.git", "other")
        self.mine, self.other = base / "mine", base / "other"
        self._repo, self._env = daexcli.REPO, dict(os.environ)
        # the real checkout, to prove it is never touched: its HEAD and its history of moves
        self.real = lambda: (self.sh(self._repo, "git", "rev-parse", "HEAD"), self.sh(self._repo, "git", "reflog", "-1", "--format=%H %gs"))
        self._real_before = self.real()
        daexcli.REPO = self.mine
        os.environ.update({k: v for k, v in self.env.items() if k.startswith("GIT_")})

    def tearDown(self):
        daexcli.REPO = self._repo
        self.assertEqual(self.real(), self._real_before, "the test touched the real checkout")
        os.environ.clear()
        os.environ.update(self._env)
        self.tmp.cleanup()

    def upstream_commit(self, text="two"):
        (self.other / "a.txt").write_text(text + "\n")
        self.sh(self.other, "git", "commit", "-qam", f"upstream: {text}")
        self.sh(self.other, "git", "push", "-q")

    def pull(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            moved = daexcli.pull_upstream()
        return moved, out.getvalue()

    def test_a_clean_checkout_moves_to_upstream_and_can_go_back(self):
        before = self.sh(self.mine, "git", "rev-parse", "HEAD")
        self.upstream_commit()
        moved, out = self.pull()
        self.assertTrue(moved)
        self.assertIn("1 new commit(s) on origin/master", out)
        self.assertIn("upstream: two", out)
        self.assertEqual((self.mine / "a.txt").read_text(), "two\n")
        self.assertEqual(self.pull(), (False, self.pull()[1]))  # up to date now
        with contextlib.redirect_stdout(io.StringIO()):
            daexcli.rollback(before, 0, restarted=False)
        self.assertEqual(self.sh(self.mine, "git", "rev-parse", "HEAD"), before)
        self.assertEqual(self.sh(self.mine, "git", "status", "--porcelain"), "")

    def test_local_changes_are_never_pulled_over(self):
        self.upstream_commit()
        (self.mine / "a.txt").write_text("mine\n")
        moved, out = self.pull()
        self.assertFalse(moved)
        self.assertIn("uncommitted changes: not pulling over them", out)
        self.assertEqual((self.mine / "a.txt").read_text(), "mine\n")

    def test_a_diverged_branch_is_left_to_you(self):
        self.upstream_commit()
        (self.mine / "b.txt").write_text("local\n")
        self.sh(self.mine, "git", "add", "b.txt")
        self.sh(self.mine, "git", "commit", "-qm", "local work")
        moved, out = self.pull()
        self.assertFalse(moved)
        self.assertIn("have both moved (1 here, 1 there)", out)
        self.assertEqual(self.sh(self.mine, "git", "log", "-1", "--format=%s"), "local work")

    def test_no_upstream_or_no_network_applies_the_checkout_as_it_is(self):
        self.sh(self.mine, "git", "remote", "set-url", "origin", str(Path(self.tmp.name) / "gone.git"))
        moved, out = self.pull()
        self.assertFalse(moved)
        self.assertIn("could not reach origin", out)
        self.sh(self.mine, "git", "branch", "--unset-upstream")
        moved, out = self.pull()
        self.assertIn("has no upstream branch", out)

    def test_the_smoke_check_names_what_does_not_load(self):
        import shutil
        daexcli.REPO = self._repo
        self.assertIsNone(daexcli.smoke_check())  # this checkout loads
        copy = Path(self.tmp.name) / "copy"
        shutil.copytree(self._repo, copy, ignore=shutil.ignore_patterns(".git", "node_modules", "tui", "experiments", "__pycache__"))
        with open(copy / "providers.py", "a") as f:
            f.write("\ndef broken(:\n")
        daexcli.REPO = copy
        problem = daexcli.smoke_check()
        self.assertIn("SyntaxError", problem)
        self.assertIn("providers.py:", problem)


class DoctorTest(Sandbox, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.model = FakeModel()
        self.model.gets = {"/v1/models": {"data": [{"id": "m"}]},
                           "/props": {"default_generation_settings": {"n_ctx": 4096}}}

    def tearDown(self):
        self.model.close()
        super().tearDown()

    def test_it_finds_what_is_wrong_and_asks_the_local_model(self):
        cfg = daexconfig.complete({"version": 2, "you": "me", "root": str(self.base),
                                   "providers": {"local": {"kind": "openai", "url": self.model.endpoint},
                                                 "far": {"kind": "openai", "url": "https://x.invalid/v1", "key": "secret:far"}},
                                   "models": {"main": {"provider": "local", "model": "m"},
                                              "memory": {"provider": "far", "model": "small"}, "embed": None}})
        daexconfig.save(cfg)
        daexconfig.config_file().chmod(0o644)
        self.model.script = [reply(calls=[("get_time", {})])]
        with mock.patch.object(daexcli, "systemd", lambda: {"systemd": False, "installed": False, "active": False,
                                                            "pid": None, "path": self.base / "unit"}):
            code, out = self.daex("doctor")
        self.assertEqual(code, 1)
        if daexcli.WIN:
            self.assertNotIn("can be read by others", out)
        else:
            self.assertIn("config.json can be read by others (644)", out)
        self.assertIn("main: m on local answers (on this machine/network), context 4,096", out)
        self.assertIn("answered and called a tool", out)  # local models are always asked
        self.assertEqual(self.model.requests[-1]["tools"][0]["function"]["name"], "get_time")
        self.assertIn("memory: small on far: its key (secret:far) is not there", out)
        self.assertIn("the Portal is not running", out)
        self.assertIn("no systemd here", out)
        # --fix makes the file private (the Portal it would start is not wanted in a test)
        with mock.patch.object(daexcli, "systemd", lambda: {"systemd": False, "installed": False, "active": False,
                                                            "pid": None, "path": self.base / "unit"}), \
                mock.patch.object(daexcli, "start_portal", lambda port: False):
            self.model.script = [reply(calls=[("get_time", {})])]
            self.daex("doctor", "--fix")
        if not daexcli.WIN:
            self.assertEqual(stat.S_IMODE(daexconfig.config_file().stat().st_mode), 0o600)


class PortalControlTest(Sandbox, unittest.TestCase):
    def test_the_code_hash_is_the_portal_s(self):
        from portal.server import code_hash
        self.assertEqual(daexcli.checkout_code(), code_hash())

    def test_windows_helpers_and_install_wrapper(self):
        fake_home = self.base / "home"
        (fake_home / ".bun/bin").mkdir(parents=True)
        (fake_home / ".bun/bin/bun.exe").write_text("")
        (fake_home / ".bun/bin/bun").write_text("")
        with mock.patch.object(Path, "home", classmethod(lambda cls: fake_home)), \
                mock.patch.object(daexcli.shutil, "which", lambda _: None):
            with mock.patch.object(daexcli, "WIN", True):
                self.assertEqual(daexcli.bun(), str(fake_home / ".bun/bin/bun.exe"))
                self.assertEqual(daexcli.tui_binary(), daexcli.REPO / "tui/dist/daex-tui.exe")
                code, out = self.daex("install")
                self.assertEqual(code, 0, out)
                cmd = fake_home / ".local/bin/daex.cmd"
                self.assertTrue(cmd.exists())
                self.assertIn(str(daexcli.REPO / "daexcli.py"), cmd.read_text())
                code, out = self.daex("install")
                self.assertEqual(code, 0, out)
                self.assertIn("already this checkout's daex", out)
                cmd.write_text("@echo off\necho unrelated\n")
                code, out = self.daex("install")
                self.assertEqual(code, 1)
                self.assertIn("something else", out)
            with mock.patch.object(daexcli, "WIN", False):
                self.assertEqual(daexcli.bun(), str(fake_home / ".bun/bin/bun"))
                self.assertEqual(daexcli.tui_binary(), daexcli.REPO / "tui/dist/daex-tui")

    def test_listener_pid_finds_who_holds_a_port(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            s.listen()
            self.assertEqual(daexcli.listener_pid(s.getsockname()[1]), os.getpid())
        self.assertIsNone(daexcli.listener_pid(free_port()))

    def test_start_restart_and_status(self):
        port = int(os.environ["DAEX_PORTAL_PORT"])
        daexconfig.save(daexconfig.complete({"version": 2}))
        with mock.patch.object(daexcli, "systemd", lambda: {"systemd": False, "installed": False, "active": False,
                                                            "pid": None, "path": self.base / "unit"}):
            try:
                self.assertTrue(daexcli.start_portal(port))
                first = daexcli.health(port)
                self.assertEqual(first["code"], daexcli.checkout_code())
                code, out = self.daex("restart")
                self.assertEqual(code, 0, out)
                second = daexcli.health(port)
                self.assertNotEqual(second["pid"], first["pid"])
                self.assertIn("this checkout", out)
                code, out = self.daex("status")
                self.assertEqual(code, 0, out)
                self.assertIn("this checkout's", out)
            finally:
                h = daexcli.health(port)
                if h:
                    daexcli.stop_pid(h["pid"])


if __name__ == "__main__":
    unittest.main()
