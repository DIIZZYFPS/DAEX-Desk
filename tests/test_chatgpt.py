"""Sign in with ChatGPT (chatgpt_auth.py) and the plan's models (providers.ChatGPTProvider),
against a fake auth.openai.com and api.openai.com on 127.0.0.1: no account, no network.

    python -m unittest tests.test_chatgpt
"""

import base64
import hashlib
import json
import os
import queue
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import chatgpt_auth  # noqa: E402
import providers  # noqa: E402


def jwt(claims: dict) -> str:
    part = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()  # noqa: E731
    return f"{part({'alg': 'RS256'})}.{part(claims)}.sig"


class FakeOpenAI:
    """auth.openai.com's authorize, token and revocation endpoints, and the plan's Responses API."""

    def __init__(self):
        self.authorized: list[dict] = []  # each authorize request's parameters
        self.token_calls: list[dict] = []
        self.revoked: list[dict] = []
        self.responses: list[dict] = []  # each /v1/responses body
        self.response_auth: list[str] = []
        self.script: list[list[dict]] = []  # SSE events per /v1/responses call
        self.wrong_state = False
        self.refuse_access: set[str] = set()  # access tokens to answer 401 to
        self.slow_refresh = 0.0
        self._n = 0
        self._spent: set[str] = set()
        self._challenge = self._nonce = ""
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):  # noqa: N802
                url = urllib.parse.urlsplit(self.path)
                q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
                if url.path == "/api/accounts/authorize":
                    fake.authorized.append(q)
                    fake._challenge, fake._nonce = q["code_challenge"], q["nonce"]
                    back = {"code": "code-1", "state": "nope" if fake.wrong_state else q["state"],
                            "scope": "chatgpt.tokens.use.direct email offline_access openid profile resource.invoke"}
                    if q["client_id"] == "dynamic_agent_client":
                        back["client_id"] = "oaiapp_test123"
                    self.send_response(302)
                    self.send_header("Location", q["redirect_uri"] + "?" + urllib.parse.urlencode(back))
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                elif url.path == "/.well-known/openid-configuration":
                    self._json(200, {"issuer": fake.issuer, "revocation_endpoint": fake.issuer + "/oauth/revoke"})
                elif url.path == "/v1/models":
                    self._json(200, {"models": [{"slug": "gpt-6.2-sol", "display_name": "GPT-6.2", "visibility": "list",
                                                 "context_window": 400000},
                                                {"slug": "hidden-one", "visibility": "hide"}]})
                else:
                    self._json(404, {})

            def do_POST(self):  # noqa: N802
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                if self.path == "/api/accounts/oauth/token":
                    form = {k: v[0] for k, v in urllib.parse.parse_qs(raw).items()}
                    fake.token_calls.append(form)
                    if form["grant_type"] == "authorization_code":
                        digest = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
                        if digest != fake._challenge or form["client_id"] != "oaiapp_test123":
                            return self._json(400, {"error": "invalid_grant", "error_description": "bad verifier"})
                        return self._json(200, fake._tokens(id_claims={"iss": fake.issuer, "aud": "oaiapp_test123",
                                                                         "nonce": fake._nonce, "email": "me@example.com", "sub": "user-1"}))
                    time.sleep(fake.slow_refresh)
                    if form["refresh_token"] in fake._spent:
                        return self._json(400, {"error": "refresh_token_reused"})
                    fake._spent.add(form["refresh_token"])
                    return self._json(200, fake._tokens())
                if self.path == "/oauth/revoke":
                    fake.revoked.append({k: v[0] for k, v in urllib.parse.parse_qs(raw).items()})
                    self.send_response(200)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if self.path == "/v1/responses":
                    auth = self.headers.get("Authorization", "")
                    fake.response_auth.append(auth)
                    if auth.removeprefix("Bearer ") in fake.refuse_access:
                        return self._json(401, {"error": {"message": "token expired"}})
                    fake.responses.append(json.loads(raw))
                    events = fake.script.pop(0)
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    for e in events:
                        self.wfile.write(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode())
                    return
                self._json(404, {})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.issuer = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.url = self.issuer + "/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def _tokens(self, id_claims: dict | None = None) -> dict:
        self._n += 1
        out = {"access_token": f"access-{self._n}", "refresh_token": f"refresh-{self._n}", "token_type": "Bearer",
               "expires_in": 3600, "scope": "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"}
        if id_claims:
            out["id_token"] = jwt(id_claims)
        return out

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def completed(*output, usage=(100, 60, 20), status="completed") -> list[dict]:
    return [{"type": "response.created", "response": {}},
            {"type": "response.output_text.delta", "delta": "…"},
            {"type": f"response.{status}", "response": {
                "status": status, "output": list(output),
                "usage": {"input_tokens": usage[0], "input_tokens_details": {"cached_tokens": usage[1]},
                          "output_tokens": usage[2]}}}]


def said(text: str) -> dict:
    return {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}


def call(call_id: str, name: str, args: dict) -> dict:
    return {"type": "function_call", "call_id": call_id, "name": name, "arguments": json.dumps(args)}


class Sandbox:
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._env = os.environ.get("XDG_CONFIG_HOME")
        os.environ["XDG_CONFIG_HOME"] = self.tmp.name
        self.fake = FakeOpenAI()

    def tearDown(self):
        self.fake.close()
        if self._env is None:
            os.environ.pop("XDG_CONFIG_HOME", None)
        else:
            os.environ["XDG_CONFIG_HOME"] = self._env
        self.tmp.cleanup()

    def browser(self, url: str) -> None:
        """The user's browser: follows the authorize page's redirect to the callback."""
        threading.Thread(target=lambda: urllib.request.urlopen(url, timeout=10).read(), daemon=True).start()

    def sign_in(self) -> dict:
        return chatgpt_auth.login(open_browser=False, port=0, issuer=self.fake.issuer, timeout=10, on_url=self.browser)


class SignInTest(Sandbox, unittest.TestCase):
    def test_the_first_sign_in_registers_the_app_and_keeps_its_client_id(self):
        s = self.sign_in()
        self.assertEqual(s["email"], "me@example.com")
        self.assertTrue(s["signedIn"] and s["plan"])
        first = self.fake.authorized[0]
        self.assertEqual(first["client_id"], "dynamic_agent_client")
        self.assertEqual(first["agent_name_hint"], "DAEX")
        self.assertEqual(first["scope"], "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct")
        self.assertEqual(first["resource"], "https://api.openai.com/v1")
        self.assertEqual(first["code_challenge_method"], "S256")
        self.assertRegex(first["redirect_uri"], r"^http://127\.0\.0\.1:\d+/auth/callback$")
        self.assertTrue(first["ext_agent_host_id"].startswith("urn:uuid:"))
        exchange = self.fake.token_calls[0]
        self.assertEqual(exchange["client_id"], "oaiapp_test123")  # the issued one, not the entrypoint
        self.assertEqual(exchange["redirect_uri"], first["redirect_uri"])
        self.assertNotIn("client_secret", exchange)
        r = chatgpt_auth.record()
        self.assertEqual((r["client_id"], r["refresh_token"]), ("oaiapp_test123", "refresh-1"))
        if sys.platform != "win32":
            for f in (chatgpt_auth.auth_file(), chatgpt_auth.host_file()):
                self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)
        # a later sign-in reuses the registration and the same host id
        chatgpt_auth.login(open_browser=False, port=0, issuer=self.fake.issuer, timeout=10, on_url=self.browser)
        again = self.fake.authorized[1]
        self.assertEqual(again["client_id"], "oaiapp_test123")
        self.assertNotIn("agent_name_hint", again)
        self.assertIn("id_token_hint", again)
        self.assertEqual(again["ext_agent_host_id"], first["ext_agent_host_id"])

    def test_an_answer_for_another_request_is_refused(self):
        self.fake.wrong_state = True
        with self.assertRaisesRegex(chatgpt_auth.AuthError, "did not match"):
            self.sign_in()
        self.assertEqual(self.fake.token_calls, [])
        self.assertFalse(chatgpt_auth.status()["signedIn"])

    def test_refresh_rotates_once_across_concurrent_users(self):
        self.sign_in()
        r = chatgpt_auth.record()
        r["expires_at"] = time.time() - 1
        chatgpt_auth._write(chatgpt_auth.auth_file(), r)
        self.fake.slow_refresh = 0.3
        got: list[str] = []
        threads = [threading.Thread(target=lambda: got.append(chatgpt_auth.token())) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        refreshes = [c for c in self.fake.token_calls if c["grant_type"] == "refresh_token"]
        self.assertEqual(len(refreshes), 1)  # the others waited, and used its result
        self.assertEqual(refreshes[0]["client_id"], "oaiapp_test123")
        self.assertEqual(refreshes[0]["resource"], "https://api.openai.com/v1")
        self.assertEqual(set(got), {"access-2"})
        self.assertEqual(chatgpt_auth.record()["refresh_token"], "refresh-2")

    def test_a_spent_refresh_token_signs_out_but_keeps_the_registration(self):
        self.sign_in()
        self.fake._spent.add("refresh-1")
        with self.assertRaises(chatgpt_auth.AuthError) as caught:
            chatgpt_auth.token(force=True)
        self.assertTrue(caught.exception.signed_out)
        self.assertIn("daex login chatgpt", str(caught.exception))
        r = chatgpt_auth.record()
        self.assertEqual(r.get("client_id"), "oaiapp_test123")
        self.assertNotIn("refresh_token", r)

    def test_idle_browser_preconnect_does_not_hang_callback_or_shutdown(self):
        import socket
        held: list[socket.socket] = []

        def browser_with_preconnect(url: str) -> None:
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            port = urllib.parse.urlsplit(q["redirect_uri"][0]).port
            # Open idle preconnect sockets before and alongside the real callback, as Chromium does.
            held.append(socket.create_connection(("127.0.0.1", port)))

            def go():
                held.append(socket.create_connection(("127.0.0.1", port)))
                urllib.request.urlopen(url, timeout=5).read()

            threading.Thread(target=go, daemon=True).start()

        try:
            started = time.time()
            s = chatgpt_auth.login(open_browser=False, port=0, issuer=self.fake.issuer, timeout=5,
                                   on_url=browser_with_preconnect)
            self.assertTrue(s["signedIn"])
            self.assertLess(time.time() - started, 4.0)
        finally:
            for sock in held:
                sock.close()

    def test_logout_revokes_and_keeps_the_registration(self):
        self.sign_in()
        self.assertTrue(chatgpt_auth.logout())
        self.assertEqual(self.fake.revoked, [{"token": "refresh-1", "token_type_hint": "refresh_token",
                                              "client_id": "oaiapp_test123"}])
        self.assertEqual(chatgpt_auth.record()["client_id"], "oaiapp_test123")
        self.assertFalse(chatgpt_auth.status()["signedIn"])


class ProviderTest(Sandbox, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.p = providers.make({"kind": "chatgpt", "url": self.fake.url, "model": "gpt-6.2-sol", "name": "chatgpt"})

    TOOL = {"type": "function", "function": {"name": "read_file", "description": "Read a file.",
                                             "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}}

    def test_a_tool_round_trip_in_the_plan_s_shape(self):
        self.fake.script = [completed(call("call_1", "read_file", {"path": "a.txt"})),
                            completed(said("It says hi."), usage=(150, 100, 5))]
        messages = [{"role": "system", "content": "You are Icarus."}, {"role": "user", "content": "what is in a.txt?"}]
        reply = self.p.chat(messages, [self.TOOL], temperature=0.7, max_tokens=2048)
        self.assertEqual(reply.finish_reason, "tool_calls")
        self.assertEqual((reply.tool_calls[0].id, reply.tool_calls[0].name), ("call_1", "read_file"))
        first = self.fake.responses[0]
        self.assertEqual((first["store"], first["stream"], first["model"]), (False, True, "gpt-6.2-sol"))
        self.assertEqual(first["instructions"], "You are Icarus.")
        for refused in ("temperature", "max_output_tokens", "previous_response_id"):
            self.assertNotIn(refused, first)
        self.assertNotIn("system", json.dumps(first["input"]))  # system-role items are refused
        self.assertEqual(first["tools"][0]["name"], "read_file")
        self.assertEqual(self.fake.response_auth[0], "Bearer access-1")
        messages += [{"role": "assistant", "content": "", "tool_calls": [
                         {"id": "call_1", "type": "function", "function": {"name": "read_file", "arguments": '{"path": "a.txt"}'}}]},
                     {"role": "tool", "tool_call_id": "call_1", "content": "hi"}]
        reply = self.p.chat(messages, [self.TOOL])
        self.assertEqual(reply.content, "It says hi.")
        self.assertEqual(self.fake.responses[1]["input"][1:], [
            {"type": "function_call", "call_id": "call_1", "name": "read_file", "arguments": '{"path": "a.txt"}'},
            {"type": "function_call_output", "call_id": "call_1", "output": "hi"}])
        self.assertEqual(self.p.usage.as_dict(), {"input": 250, "cached": 160, "output": 25})

    def test_unanswered_calls_and_orphan_results_are_made_whole(self):
        _, items = providers.to_responses([
            {"role": "user", "content": "go"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "function": {"name": "x", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "gone", "content": "old"},
            {"role": "system", "content": "a note"}])
        self.assertEqual([i.get("type") or i["role"] for i in items],
                         ["user", "function_call", "function_call_output", "user", "developer"])
        self.assertEqual(items[2]["output"], "(no result)")

    def test_an_expired_token_is_refreshed_and_the_request_sent_again(self):
        self.fake.refuse_access.add("access-1")
        self.fake.script = [completed(said("ok"))]
        self.assertEqual(self.p.chat([{"role": "user", "content": "hi"}]).content, "ok")
        self.assertEqual(self.fake.response_auth, ["Bearer access-1", "Bearer access-2"])

    def test_the_plan_s_limit_is_said_plainly(self):
        self.fake.script = [[{"type": "response.failed", "response": {"error": {
            "code": "subscription_sharing_usage_limit_exceeded", "message": "try again at 5pm"}}}]]
        with self.assertRaises(providers.ProviderError) as caught:
            self.p.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(caught.exception.kind, "limit")
        self.assertIn("usage limit", str(caught.exception))

    def test_models_lists_only_what_the_plan_shows(self):
        self.assertEqual(self.p.models(), ["gpt-6.2-sol"])
        self.assertEqual(self.p.context_size(), 400000)
        self.assertFalse(self.p.local)
        self.assertEqual(self.p.describe()["kind"], "chatgpt")

    def test_not_signed_in_is_an_auth_problem_with_the_fix(self):
        chatgpt_auth.logout()
        with self.assertRaises(providers.ProviderError) as caught:
            self.p.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(caught.exception.kind, "auth")
        self.assertIn("daex login chatgpt", str(caught.exception))


class WorkerOnChatGPTTest(Sandbox, unittest.TestCase):
    """The agent, run by the config on a ChatGPT plan: hello, a tool, an answer."""

    def test_a_turn_on_the_plan(self):
        self.sign_in()
        base = Path(self.tmp.name)
        proj = base / "proj"
        proj.mkdir()
        (proj / "notes.txt").write_text("the answer is 42\n")
        cfg = {"version": 2, "providers": {"chatgpt": {"kind": "chatgpt", "url": self.fake.url}},
               "models": {"main": {"provider": "chatgpt", "model": "gpt-6.2-sol"}, "embed": None}}
        (base / "daex").mkdir(exist_ok=True)
        (base / "daex/config.json").write_text(json.dumps(cfg))
        self.fake.script = [completed(call("call_a", "read_file", {"path": "notes.txt"})), completed(said("It is 42."))]
        env = {**os.environ, "XDG_CONFIG_HOME": str(base), "XDG_STATE_HOME": str(base / "s"), "PYTHONDONTWRITEBYTECODE": "1"}
        proc = subprocess.Popen([sys.executable, "-u", str(REPO / "agent_stdio.py"), "--root", str(proj),
                                 "--projects", str(base / "projects.json")],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=env)
        lines: "queue.Queue[str]" = queue.Queue()
        threading.Thread(target=lambda: [lines.put(line) for line in proc.stdout], daemon=True).start()

        def until(kind, timeout=20):
            end = time.time() + timeout
            while time.time() < end:
                e = json.loads(lines.get(timeout=end - time.time()))
                if e["type"] == kind:
                    return e
            raise AssertionError("timed out")

        try:
            proc.stdin.write(json.dumps({"v": 1, "type": "hello", "data": {"surface": "text", "caps": {}}}) + "\n")
            proc.stdin.flush()
            self.assertEqual(until("hello")["data"]["model"],
                             {"provider": "chatgpt", "kind": "chatgpt", "model": "gpt-6.2-sol", "local": False})
            proc.stdin.write(json.dumps({"v": 1, "type": "message.user", "data": {"text": "what is the answer?", "ref": 1}}) + "\n")
            proc.stdin.flush()
            self.assertEqual(until("message.final")["data"]["text"], "It is 42.")
            first, second = self.fake.responses
            self.assertNotIn("temperature", first)
            self.assertIn(str(proj), first["instructions"])
            self.assertIn("the answer is 42", json.dumps(second["input"]))
        finally:
            proc.stdin.close()
            proc.wait(10)
            proc.stdout.close()


if __name__ == "__main__":
    unittest.main()
