"""The one config (daexconfig.py): migration, validation, secrets, and the agent and Portal
following it.

    python -m unittest tests.test_config
"""

import json
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(Path(__file__).resolve().parent), str(REPO)]

import daexconfig  # noqa: E402
import test_portal  # noqa: E402
from test_protocol import Bridge, FakeModel, of, reply  # noqa: E402

try:
    import jsonschema
except ImportError:  # the schema check is skipped without it
    jsonschema = None

SCHEMA = json.loads((REPO / "schema/v1/config.json").read_text())

# The config the TUI wrote before version 2, as it is on the developer's machine.
V1 = {"you": "diizzy", "endpoint": "http://127.0.0.1:8080/v1", "model": "Qwen4-35B-A3B-UD-Q4_K_XL",
      "root": "/home/diizzy/Projects/DAEX-Desk", "budget": 0, "maxTurns": 15,
      "hands": ["read", "write", "run"],
      "look": {"scheme": "rose", "space": "crop", "fall": 2, "boxes": "focus"}}


def schema_check(test, cfg):
    if jsonschema is not None:
        jsonschema.validate(cfg, SCHEMA)


class Env:
    """XDG folders of the test's own, never the user's."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self._env = {k: os.environ.get(k) for k in ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "DAEX_TEST_KEY")}
        os.environ["XDG_CONFIG_HOME"] = str(self.base / "config")
        os.environ["XDG_STATE_HOME"] = str(self.base / "state")

    def tearDown(self):
        for k, v in self._env.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        self.tmp.cleanup()


class ConfigTest(Env, unittest.TestCase):
    def test_version_1_migrates_keeping_everything(self):
        cfg, changed = daexconfig.migrate(dict(V1, extra={"kept": True}))
        self.assertTrue(changed)
        self.assertEqual(cfg["version"], 2)
        self.assertEqual(cfg["providers"]["local"], {"kind": "openai", "url": "http://127.0.0.1:8080/v1"})
        self.assertEqual(cfg["models"]["main"],
                         {"provider": "local", "model": "Qwen4-35B-A3B-UD-Q4_K_XL", "context": 0})
        # the Portal's embedder default stays what it was
        self.assertEqual(cfg["providers"]["embed"]["url"], "http://127.0.0.1:8090/v1")
        self.assertEqual(cfg["models"]["embed"], {"provider": "embed"})
        self.assertEqual(cfg["agent"]["hands"], ["read", "write", "run"])
        self.assertEqual(cfg["agent"]["maxTurns"], 15)
        self.assertEqual(cfg["tui"]["look"]["scheme"], "rose")
        self.assertEqual((cfg["you"], cfg["root"]), ("diizzy", "/home/diizzy/Projects/DAEX-Desk"))
        self.assertEqual(cfg["extra"], {"kept": True})  # unknown keys survive
        for old in ("endpoint", "model", "look", "maxTurns", "hands", "budget"):
            self.assertNotIn(old, cfg)
        self.assertEqual(daexconfig.validate(cfg), [])
        schema_check(self, cfg)
        again, changed = daexconfig.migrate(cfg)  # version 2 stays as it is
        self.assertFalse(changed)
        self.assertEqual(again, cfg)

    def test_v1_with_its_own_embedder_or_none_yet(self):
        cfg, _ = daexconfig.migrate({"endpoint": "http://x:1/v1", "embedder": "http://e:2/v1"})
        self.assertEqual(cfg["providers"]["embed"]["url"], "http://e:2/v1")
        cfg, _ = daexconfig.migrate({"you": "me"})  # setup never finished: nothing to run on
        self.assertEqual((cfg["providers"], cfg["models"]["main"]), ({}, None))

    def test_defaults_fill_what_is_left_out_and_keep_what_is_not(self):
        cfg = daexconfig.complete({"version": 2, "providers": {}, "models": {"main": None},
                                   "agent": {"maxTurns": 3}})
        self.assertEqual(cfg["agent"]["maxTurns"], 3)
        self.assertEqual(cfg["agent"]["compaction"], "extractive")
        self.assertEqual(cfg["portal"]["lendModel"], "local")
        schema_check(self, cfg)

    def test_read_a_missing_a_broken_and_a_good_file(self):
        path = daexconfig.config_file()
        cfg, problems = daexconfig.read()
        self.assertEqual((cfg["version"], problems), (2, []))
        path.parent.mkdir(parents=True)
        path.write_text("{not json")
        cfg, problems = daexconfig.read()
        self.assertEqual(cfg["providers"], {})
        self.assertIn("cannot be read", problems[0])
        path.write_text(json.dumps(V1))
        cfg, problems = daexconfig.read()
        self.assertEqual((cfg["models"]["main"]["provider"], problems), ("local", []))

    def test_validation_says_what_is_wrong(self):
        cfg = daexconfig.complete({
            "version": 2,
            "providers": {"a": {"kind": "anthropic"}, "b": {"kind": "openai"},
                          "c": {"kind": "magic", "url": "ftp://x"}},
            "models": {"main": {"provider": "nope"}, "embed": {"provider": "a"},
                       "memory": {"provider": "a"}},
            "agent": {"hands": ["read", "fly"], "temperature": 5, "maxTurns": 0},
            "portal": {"lendModel": "everyone"}})
        problems = "\n".join(daexconfig.validate(cfg))
        for words in ("a: an anthropic provider needs a key", "b: an openai provider needs a url",
                      "c: kind must be", "c: url must start", "models.main: no provider called 'nope'",
                      "Anthropic has no embeddings", "models.memory: name the model",
                      "agent.hands", "agent.temperature", "agent.maxTurns", "portal.lendModel"):
            self.assertIn(words, problems)

    def test_save_is_private_and_atomic(self):
        cfg, _ = daexconfig.migrate(V1)
        daexconfig.save(cfg)
        path = daexconfig.config_file()
        if sys.platform != "win32":
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(json.loads(path.read_text()), cfg)
        self.assertFalse(path.with_name("config.json.tmp").exists())

    def test_secrets_are_kept_apart_and_resolved(self):
        daexconfig.set_secret("anthropic", "sk-ant-123456")
        path = daexconfig.secrets_file()
        if sys.platform != "win32":
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(daexconfig.resolve("secret:anthropic"), "sk-ant-123456")
        self.assertIsNone(daexconfig.resolve("secret:other"))
        os.environ["DAEX_TEST_KEY"] = "from-env"
        self.assertEqual(daexconfig.resolve("env:DAEX_TEST_KEY"), "from-env")
        self.assertEqual(daexconfig.resolve("plain-key"), "plain-key")
        daexconfig.set_secret("anthropic", None)
        self.assertEqual(daexconfig.secrets(), {})

    def test_model_for_a_role(self):
        daexconfig.set_secret("anthropic", "sk-ant-1")
        cfg = daexconfig.complete({
            "version": 2,
            "providers": {"anthropic": {"kind": "anthropic", "key": "secret:anthropic"},
                          "local": {"kind": "openai", "url": "http://127.0.0.1:8080/v1"}},
            "models": {"main": {"provider": "anthropic", "model": "claude-sonnet-5-5"},
                       "memory": None, "embed": {"provider": "local", "model": "e5"}}})
        main = daexconfig.model_for(cfg, "main")
        self.assertEqual((main["kind"], main["url"], main["key"], main["keyRef"], main["model"], main["name"]),
                         ("anthropic", "https://api.anthropic.com", "sk-ant-1", "secret:anthropic",
                          "claude-sonnet-5-5", "anthropic"))
        self.assertEqual(daexconfig.model_for(cfg, "memory")["model"], "claude-sonnet-5-5")  # main's
        self.assertEqual(daexconfig.model_for(cfg, "embed")["model"], "e5")
        cfg["models"]["embed"] = None
        self.assertIsNone(daexconfig.model_for(cfg, "embed"))

    def test_shown_hides_keys_written_into_the_config(self):
        cfg = daexconfig.complete({"version": 2, "providers": {
            "x": {"kind": "openai", "url": "https://h/v1", "key": "sk-live-abcdef"},
            "y": {"kind": "anthropic", "key": "secret:y"}}})
        shown = daexconfig.shown(cfg)
        self.assertEqual(shown["providers"]["x"]["key"], "••••cdef")
        self.assertEqual(shown["providers"]["y"]["key"], "secret:y")
        self.assertEqual(cfg["providers"]["x"]["key"], "sk-live-abcdef")  # the config is untouched

    def test_local_means_this_machine_or_network(self):
        for url in ("http://127.0.0.1:8080/v1", "http://localhost:11434/v1", "http://192.168.1.5/v1",
                    "http://10.0.0.2:8000/v1", "http://100.101.1.2:8080/v1", "http://desk.tail1.ts.net/v1"):
            self.assertTrue(daexconfig.is_local(url), url)
        for url in ("https://api.openai.com/v1", "https://api.anthropic.com", "http://8.8.8.8/v1", ""):
            self.assertFalse(daexconfig.is_local(url), url)

    def test_signature_follows_what_an_agent_runs_with(self):
        cfg, _ = daexconfig.migrate(V1)
        first = daexconfig.signature(cfg)
        cfg["tui"]["look"]["scheme"] = "ash"
        self.assertEqual(daexconfig.signature(cfg), first)  # the look is the TUI's business
        cfg["agent"]["temperature"] = 0.2
        self.assertNotEqual(daexconfig.signature(cfg), first)
        cfg["providers"]["k"] = {"kind": "anthropic", "key": "secret:k"}
        before = daexconfig.signature(cfg)
        daexconfig.set_secret("k", "new-key")
        self.assertNotEqual(daexconfig.signature(cfg), before)  # a new key restarts agents too

    def test_dotted_paths(self):
        cfg = daexconfig.complete({})
        daexconfig.set_path(cfg, "agent.maxTurns", daexconfig.parse_value("7"))
        daexconfig.set_path(cfg, "providers.local", daexconfig.parse_value('{"kind":"openai","url":"http://x/v1"}'))
        daexconfig.set_path(cfg, "you", daexconfig.parse_value("diizzy"))
        self.assertEqual(daexconfig.get_path(cfg, "agent.maxTurns"), 7)
        self.assertEqual(daexconfig.get_path(cfg, "providers.local.kind"), "openai")
        self.assertEqual(cfg["you"], "diizzy")
        daexconfig.unset_path(cfg, "providers.local")
        with self.assertRaises(KeyError):
            daexconfig.get_path(cfg, "providers.local")


class WorkerConfigTest(Env, unittest.TestCase):
    """agent_stdio.py with no --endpoint reads its model and settings from the config."""

    def setUp(self):
        super().setUp()
        self.model = FakeModel()
        self.model.gets = {"/props": {"default_generation_settings": {"n_ctx": 32768}}}
        self.bridge = None

    def tearDown(self):
        if self.bridge:
            self.bridge.proc.kill()
            self.bridge.proc.wait()
            self.bridge.proc.stdin.close()
            self.bridge.proc.stdout.close()
        self.model.close()
        super().tearDown()

    def start(self, cfg: dict):
        path = self.base / "cfg.json"
        path.write_text(json.dumps(cfg))
        # Bridge always names an endpoint; this one runs the worker on the config alone.
        self.bridge = Bridge.__new__(Bridge)
        import queue
        import subprocess
        import threading
        self.bridge.proc = subprocess.Popen(
            [sys.executable, "-u", str(REPO / "agent_stdio.py"), "--config", str(path),
             "--projects", str(self.base / "projects.json")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        self.bridge.events, self.bridge.lines = [], queue.Queue()
        threading.Thread(target=self.bridge._read, daemon=True).start()
        self.bridge.send("hello", surface="text", caps={})
        return self.bridge.until(of("hello"))

    def test_the_main_model_its_name_key_and_temperature_come_from_the_config(self):
        daexconfig.set_secret("hosted", "sk-test-1")
        hello = self.start({"version": 2,
                            "providers": {"hosted": {"kind": "openai", "url": self.model.endpoint,
                                                     "key": "secret:hosted"}},
                            "models": {"main": {"provider": "hosted", "model": "big-model"}, "embed": None},
                            "agent": {"temperature": 0.3}})
        self.assertEqual(hello["data"]["model"],
                         {"provider": "hosted", "kind": "openai", "model": "big-model", "local": True})
        self.assertEqual(hello["data"]["endpoint"], self.model.endpoint)
        self.model.script = [reply("Hi.")]
        self.bridge.send("message.user", ref=1, text="hello")
        self.bridge.until(of("message.final"))
        sent = self.model.requests[-1]
        self.assertEqual((sent["model"], sent["temperature"]), ("big-model", 0.3))
        self.assertEqual(self.model.headers[-1]["authorization"], "Bearer sk-test-1")
        usage = [e for e in self.bridge.events if e["type"] == "status" and e["data"]["kind"] == "context"]
        self.assertEqual(usage[-1]["data"]["context"]["usage"], {"input": 100, "cached": 0, "output": 10})

    def test_a_config_with_no_model_says_so(self):
        import queue
        import subprocess
        path = self.base / "cfg.json"
        path.write_text(json.dumps({"version": 2, "providers": {}, "models": {"main": None}}))
        proc = subprocess.run([sys.executable, "-u", str(REPO / "agent_stdio.py"), "--config", str(path)],
                              input="", capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("no model is set up", proc.stdout)


class PortalConfigTest(test_portal.PortalTest):
    """The Portal runs agents on the config, and a change to it reaches them."""

    def write_config(self, endpoint):
        cfg, _ = daexconfig.migrate({"root": str(self.root), "endpoint": endpoint, "budget": 16000,
                                     "maxTurns": 5, "embedder": ""})
        daexconfig.save(cfg)
        return cfg

    def test_a_changed_config_restarts_the_agent_between_turns(self):
        self.write_config(self.model.endpoint)
        c = self.client()
        self.assertEqual(c.hello["data"]["model"]["kind"], "openai")
        self.model.script = [reply("one")]
        c.send("message.user", ref=1, text="first")
        c.until(of("message.final"))
        other = FakeModel()
        try:
            # A turn is running when the config changes: it finishes on the old model.
            self.model.script = [reply("slow", delay=4.0)]
            c.send("message.user", ref=2, text="second")
            c.until(of("status", kind="thinking"))
            self.write_config(other.endpoint)
            self.assertEqual(c.until(of("message.final"), timeout=20)["data"]["text"], "slow")
            other.script = [reply("from the other")]
            time.sleep(3)  # the Portal notices (every 2 s) and restarts the agent after the turn
            c.send("message.user", ref=3, text="third")
            # turns go on being numbered where they were, across the restart
            final = c.until(lambda e: e["type"] == "message.final" and e["data"]["turn"] == 3, timeout=30)
            self.assertEqual(final["data"]["text"], "from the other")
            self.assertEqual(len(other.requests), 1)
            # the conversation went on: the other model saw the turns before
            contents = [m.get("content") for m in other.requests[0]["messages"]]
            self.assertIn("first", contents)
        finally:
            other.close()

    def test_older_tuis_may_still_send_settings_in_the_hello(self):
        self.write_config(self.model.endpoint)
        c = self.client(agent={"endpoint": "http://ignored:1/v1", "budget": 1})
        self.model.script = [reply("still the config's")]
        c.send("message.user", ref=1, text="hi")
        self.assertEqual(c.until(of("message.final"))["data"]["text"], "still the config's")


if __name__ == "__main__":
    unittest.main()
