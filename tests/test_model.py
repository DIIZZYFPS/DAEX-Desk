"""The desktop's model lent to paired devices through the Portal (portal/model.py).

    python -m unittest tests.test_model
"""

import http.client
import json
import os
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent)]

import test_portal  # noqa: E402
from test_projects import FakeGate  # noqa: E402
from test_protocol import FakeModel, reply  # noqa: E402


class ModelLendingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.env = {k: os.environ.get(k) for k in ("XDG_CONFIG_HOME", "XDG_STATE_HOME")}
        os.environ["XDG_CONFIG_HOME"] = str(base / "config")
        os.environ["XDG_STATE_HOME"] = str(base / "state")
        self.model = FakeModel()
        self.model.gets = {
            "/v1/models": {"object": "list", "data": [{"id": "qwen4-35b"}]},
            "/props": {"default_generation_settings": {"n_ctx": 131072}, "model_path": "/secret/q.gguf"},
        }
        (base / "config/daex").mkdir(parents=True)
        (base / "config/daex/config.json").write_text(json.dumps({"endpoint": self.model.endpoint}))
        from portal.config import Device, local_token, save_devices
        self.token = local_token()
        save_devices([Device("pixel", "pixel", may=["chat", "read"]),
                      Device("watch", "watch", may=["read"])])
        self.portal = test_portal.PortalProcess(base / "state/daex/portal.db", gate=FakeGate(self.token))

    def tearDown(self):
        self.portal.stop()
        self.model.close()
        for k, v in self.env.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        self.tmp.cleanup()

    def get(self, port, path, **headers):
        request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=10) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.load(e)

    def discover(self, **headers):
        return self.get(self.portal.port, "/v1/model", **headers)

    def test_a_device_discovers_the_model(self):
        status, info = self.discover(**{"X-Node": "pixel"})
        self.assertEqual(status, 200)
        port = info["port"]
        self.assertNotEqual(port, self.portal.port)
        self.assertEqual(info["base"], f"http://127.0.0.1:{port}/v1")
        self.assertEqual((info["ready"], info["model"], info["n_ctx"], info["api"]),
                         (True, "qwen4-35b", 131072, "openai"))

    def test_models_and_props_pass_and_props_says_only_the_context(self):
        port = self.discover(**{"X-Node": "pixel"})[1]["port"]
        self.assertEqual(self.get(port, "/v1/models", **{"X-Node": "pixel"})[1]["data"][0]["id"], "qwen4-35b")
        status, props = self.get(port, "/props", **{"X-Node": "pixel"})
        self.assertEqual(props, {"default_generation_settings": {"n_ctx": 131072}})

    def test_a_completion_streams_through(self):
        port = self.discover(**{"X-Node": "pixel"})[1]["port"]
        self.model.script = [reply("one two three")]
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        body = json.dumps({"messages": [{"role": "user", "content": "count"}], "stream": True})
        conn.request("POST", "/v1/chat/completions", body,
                     {"Content-Type": "application/json", "X-Node": "pixel"})
        response = conn.getresponse()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader("Content-Type"), "text/event-stream")
        first = response.readline()  # arrives before the rest is written: it streams
        t = time.time()
        rest = response.read().decode()
        self.assertGreater(time.time() - t, 0.05)
        self.assertIn('"one "', first.decode())
        self.assertIn("data: [DONE]", rest)
        self.assertEqual(self.model.requests[-1]["messages"][0]["content"], "count")
        conn.close()

    def test_a_plain_completion_and_the_local_token(self):
        port = self.discover(Authorization=f"Bearer {self.token}")[1]["port"]
        self.model.script = [reply("hello")]
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/chat/completions", method="POST",
            data=json.dumps({"messages": [{"role": "user", "content": "hi"}]}).encode(),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.token}"})
        with urllib.request.urlopen(request, timeout=10) as r:
            self.assertEqual(json.load(r)["choices"][0]["message"]["content"], "hello")

    def test_who_may_not_use_it_is_refused(self):
        port = self.discover(**{"X-Node": "pixel"})[1]["port"]
        self.assertEqual(self.discover(**{"X-Node": "watch"})[0], 403)  # may read, not chat
        self.assertEqual(self.get(port, "/v1/models", **{"X-Node": "watch"})[0], 403)
        status, body = self.get(port, "/v1/models", **{"X-Node": "stranger"})
        self.assertEqual(status, 403)
        self.assertIn("stranger", body["error"])
        self.assertEqual(self.get(port, "/v1/models")[0], 401)  # local, no token
        self.assertEqual(self.get(port, "/slots", **{"X-Node": "pixel"})[0], 404)  # only what is lent

    def test_a_model_server_that_is_down_says_so(self):
        self.model.close()
        status, info = self.discover(**{"X-Node": "pixel"})
        self.assertEqual((status, info["ready"]), (200, False))
        port = info["port"]
        status, body = self.get(port, "/v1/models", **{"X-Node": "pixel"})
        self.assertEqual(status, 502)
        self.model = FakeModel()  # for tearDown

    def configure(self, **portal_and_providers):
        import daexconfig
        cfg, _ = daexconfig.migrate({"endpoint": self.model.endpoint})
        for dotted, value in portal_and_providers.items():
            daexconfig.set_path(cfg, dotted.replace("__", "."), value)
        daexconfig.save(cfg)

    def complete(self, port, model="whatever"):
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/chat/completions", method="POST",
            data=json.dumps({"model": model, "messages": [{"role": "user", "content": "hi"}]}).encode(),
            headers={"Content-Type": "application/json", "X-Node": "pixel"})
        try:
            with urllib.request.urlopen(request, timeout=10) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.load(e)

    def test_lending_can_be_turned_off(self):
        port = self.discover(**{"X-Node": "pixel"})[1]["port"]
        self.configure(portal__lendModel="off")
        status, body = self.discover(**{"X-Node": "pixel"})
        self.assertEqual(status, 503)
        status, body = self.complete(port)
        self.assertEqual(status, 503)
        self.assertIn("lendModel", body["error"])
        self.assertEqual(self.model.requests, [])

    def test_the_upstream_key_is_added_and_the_device_token_is_not_passed_on(self):
        import daexconfig
        daexconfig.set_secret("local", "sk-upstream")
        self.configure(providers__local__key="secret:local")
        port = self.discover(**{"X-Node": "pixel"})[1]["port"]
        self.model.script = [reply("hello")]
        status, _ = self.complete(port, model="phone-model")
        self.assertEqual(status, 200)
        self.assertEqual(self.model.headers[-1]["authorization"], "Bearer sk-upstream")
        self.assertNotIn("x-node", self.model.headers[-1])
        # a server on this machine serves the model it has: the request passes untouched
        self.assertEqual(self.model.requests[-1]["model"], "phone-model")

    def test_a_hosted_model_is_lent_only_when_allowed_and_asked_for_by_its_name(self):
        from portal.config import Settings
        from portal.model import _named
        hosted = Settings(endpoint="https://api.example.com/v1", lend="local", lent_model="gpt-x")
        self.assertIsNone(hosted.lent_upstream())  # it would spend the key: not by default
        hosted.lend = "any"
        self.assertEqual(hosted.lent_upstream(), "https://api.example.com/v1")
        body = json.dumps({"model": "phone-model", "messages": []}).encode()
        self.assertEqual(json.loads(_named(body, "gpt-x", "https://api.example.com/v1"))["model"], "gpt-x")
        self.assertEqual(_named(body, "gpt-x", "http://127.0.0.1:8080/v1"), body)


if __name__ == "__main__":
    unittest.main()
