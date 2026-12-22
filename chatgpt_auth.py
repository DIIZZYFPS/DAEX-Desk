"""Sign in with ChatGPT: a ChatGPT plan's usage, for an open-source app run locally.

OpenAI's flow for open-source apps (developers.openai.com/siwc/token-sharing-open-source):
the browser signs in at auth.openai.com (authorization code + PKCE, a callback on 127.0.0.1),
the first sign-in registers this app and returns its own client id (`oaiapp_...`), which is
kept and reused, and the tokens it gets call the Responses API at api.openai.com/v1. No client
secret and no API key. Usage counts against the signed-in user's plan.

Kept in ~/.config/daex, owner-only (0600), never logged:
    chatgpt-host.json   {"ext_agent_host_id": "urn:uuid:..."}   one per machine, not a secret
    chatgpt-auth.json   the client id, the account, and the tokens

Access tokens last an hour and refresh tokens rotate on every use: a refresh replaces both, and
the old refresh token is spent. The Portal runs several agents, so a refresh holds a file lock
and re-reads the record first: whoever refreshed already, the others use their result.

    python -m chatgpt_auth login | status | logout      (or: daex login chatgpt)
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import html
import json
import os
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import daexconfig

ISSUER = "https://auth.openai.com"
RESOURCE = "https://api.openai.com/v1"
SCOPE = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
PLAN_SCOPE = "chatgpt.tokens.use.direct"  # without it, a sign-in is identity only
REGISTER = "dynamic_agent_client"  # the first sign-in's entrypoint, never a client id to keep
APP_NAME = "DAEX"
PORT = 1455  # the callback's preferred port; only the port may vary between sign-ins
CALLBACK = "/auth/callback"
EARLY = 120  # refresh this many seconds before the access token expires


class AuthError(Exception):
    """Signing in, or keeping signed in, failed. `signed_out`: a new sign-in is needed."""

    def __init__(self, message: str, signed_out: bool = False):
        super().__init__(message)
        self.signed_out = signed_out


# ---------- where it is kept ----------
def host_file() -> Path:
    return daexconfig.config_dir() / "chatgpt-host.json"


def auth_file() -> Path:
    return daexconfig.config_dir() / "chatgpt-auth.json"


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
        f.write("\n")
    os.replace(tmp, path)


def host_id() -> str:
    """This machine's opaque id for OpenAI (a random UUID, nothing about the user), kept for
    good: it is what a later sign-in is recognised by."""
    saved = _read(host_file()).get("ext_agent_host_id")
    if saved:
        return str(saved)
    made = f"urn:uuid:{uuid.uuid4()}"
    _write(host_file(), {"ext_agent_host_id": made})
    return made


def record() -> dict:
    return _read(auth_file())


def status() -> dict:
    """What can be said without a request: signed in, as whom, until when. No token in it."""
    r = record()
    return {"signedIn": bool(r.get("refresh_token")), "email": r.get("email"),
            "registered": bool(r.get("client_id")), "expiresAt": r.get("expires_at"),
            "plan": PLAN_SCOPE in str(r.get("scope") or "").replace("+", " ").split()}


# ---------- HTTP ----------
def _post_form(url: str, fields: dict, timeout: float = 30) -> dict:
    data = urllib.parse.urlencode({k: v for k, v in fields.items() if v is not None}).encode()
    request = urllib.request.Request(url, data=data, method="POST", headers={
        "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json",
        "User-Agent": "daex-desk"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read() or b"{}")
        except ValueError:
            body = {}
        finally:
            exc.close()
        err = body.get("error") if isinstance(body, dict) else None
        if isinstance(err, dict):  # {"error": {"code", "message"}}
            code, detail = err.get("code") or err.get("type"), err.get("message")
        else:  # OAuth's own: {"error": "invalid_grant", "error_description": "..."}
            code, detail = err, body.get("error_description") if isinstance(body, dict) else None
        raise AuthError(f"{code or exc.code}: {detail or exc.reason}",
                        signed_out=code in ("invalid_grant", "refresh_token_reused", "invalid_client")) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise AuthError(f"auth.openai.com unreachable: {getattr(exc, 'reason', exc)}") from None
    except ValueError:
        raise AuthError("auth.openai.com answered with something not JSON") from None


def _claims(id_token: str) -> dict:
    """The ID token's claims. Its signature is not checked here: it came straight from the
    issuer's token endpoint over TLS, which OpenID Connect accepts in place of one (Core 3.1.3.7)."""
    try:
        payload = id_token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError):
        raise AuthError("the sign-in returned an ID token that cannot be read") from None


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


# ---------- signing in ----------
class _CallbackServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    block_on_close = False


class _Callback(BaseHTTPRequestHandler):
    result: dict = {}
    done = threading.Event()
    timeout = 5  # never let an idle browser preconnect socket stall shutdown

    def do_GET(self):  # noqa: N802
        url = urllib.parse.urlsplit(self.path)
        if url.path != CALLBACK:
            self.send_error(404)
            return
        q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        already = type(self).done.is_set()
        ok = already or ("code" in q and "error" not in q)
        page = ("<h2>Signed in.</h2><p>You can close this tab and go back to DAEX.</p>" if ok else
                f"<h2>Not signed in.</h2><p>{html.escape(q.get('error_description') or q.get('error') or 'no code came back')}</p>")
        body = f"<!doctype html><meta charset=utf-8><title>DAEX</title><body style='font:16px sans-serif;margin:3em'>{page}".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()
        if not already:
            type(self).result.update(q)
            type(self).done.set()

    def log_message(self, *args):  # the query holds the code: never logged
        pass


def _listen(port: int) -> _CallbackServer:
    handler = type("Callback", (_Callback,), {"result": {}, "done": threading.Event()})
    for p in (port, 0):  # the preferred port, else any free one
        try:
            return _CallbackServer(("127.0.0.1", p), handler)
        except OSError:
            continue
    raise AuthError("could not listen on 127.0.0.1 for the sign-in's callback")


def login(open_browser: bool = True, port: int = PORT, issuer: str = ISSUER, timeout: float = 600,
          on_url=None, login_hint: str | None = None) -> dict:
    """Sign in in the browser; returns status(). `on_url(url)` is told the address to open
    (for a browser on another machine: forward the callback's port over SSH first)."""
    saved = record()
    client_id = saved.get("client_id") if saved.get("issuer", issuer) == issuer else None
    verifier = _b64url(secrets.token_bytes(48))
    state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    server = _listen(port)
    redirect = f"http://127.0.0.1:{server.server_address[1]}{CALLBACK}"
    params = {
        "client_id": client_id or REGISTER,
        "agent_name_hint": None if client_id else APP_NAME,
        "ext_agent_host_id": host_id(),
        "id_token_hint": saved.get("id_token") if client_id and saved.get("refresh_token") else None,
        "login_hint": login_hint,
        "response_type": "code",
        "redirect_uri": redirect,
        "scope": SCOPE,
        "resource": RESOURCE,
        "state": state,
        "nonce": nonce,
        "code_challenge_method": "S256",
        "code_challenge": _b64url(hashlib.sha256(verifier.encode()).digest()),
    }
    url = f"{issuer}/api/accounts/authorize?" + urllib.parse.urlencode({k: v for k, v in params.items() if v})
    handler = server.RequestHandlerClass
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()  # listening before the browser opens
    try:
        if on_url:
            on_url(url)
        if open_browser:
            with contextlib.suppress(Exception):
                webbrowser.open(url)
        if not handler.done.wait(timeout):
            raise AuthError(f"no sign-in came back within {int(timeout)}s")
    finally:
        server.shutdown()
        server.server_close()
    got = handler.result
    if got.get("state") != state:
        raise AuthError("the sign-in's answer did not match its request (state): try again")
    if got.get("error") or not got.get("code"):
        raise AuthError(f"not signed in: {got.get('error_description') or got.get('error') or 'no code came back'}")
    client_id = client_id or got.get("client_id")
    if not client_id or client_id == REGISTER:
        raise AuthError("the sign-in did not register this app (no client id came back): try again")
    # keep the registration before anything else can fail, so the next try reuses it
    _write(auth_file(), {**({} if saved.get("issuer", issuer) != issuer else saved),
                         "issuer": issuer, "client_id": client_id, "ext_agent_host_id": host_id()})
    tokens = _post_form(f"{issuer}/api/accounts/oauth/token", {
        "grant_type": "authorization_code", "client_id": client_id, "code": got["code"],
        "code_verifier": verifier, "redirect_uri": redirect, "resource": RESOURCE})
    claims = _claims(str(tokens.get("id_token") or ""))
    audience = claims.get("aud")
    if claims.get("nonce") != nonce or claims.get("iss") not in (issuer, issuer + "/") or \
            client_id not in (audience if isinstance(audience, list) else [audience]):
        raise AuthError("the sign-in's ID token is not for this request (nonce, issuer or audience)")
    _keep(issuer, client_id, tokens, claims)
    s = status()
    if not s["plan"]:
        raise AuthError("signed in, but ChatGPT plan usage was not granted: sign in again and allow it")
    return s


def _keep(issuer: str, client_id: str, tokens: dict, claims: dict | None = None) -> dict:
    """The token set and the account, replaced together (a refresh token is never reused)."""
    if not tokens.get("access_token") or not tokens.get("refresh_token"):
        raise AuthError("the token endpoint answered without tokens")
    r = record()
    now = time.time()
    r.update({
        "issuer": issuer, "client_id": client_id, "ext_agent_host_id": host_id(),
        "access_token": tokens["access_token"], "refresh_token": tokens["refresh_token"],
        "token_type": tokens.get("token_type", "Bearer"), "scope": tokens.get("scope") or r.get("scope") or SCOPE,
        "expires_at": now + float(tokens.get("expires_in") or 3600),
        "earliest_refresh_at": tokens.get("earliest_refresh_at"), "saved_at": now,
    })
    if tokens.get("id_token"):
        r["id_token"] = tokens["id_token"]
    if claims:
        r.update({"email": claims.get("email"), "subject": claims.get("sub")})
    _write(auth_file(), r)
    return r


# ---------- staying signed in ----------
_THREAD_LOCK = threading.Lock()


@contextlib.contextmanager
def _locked():
    """One refresh at a time across threads and processes: a refresh token is spent when used."""
    path = auth_file().with_name("chatgpt-auth.lock")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with _THREAD_LOCK:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if sys.platform == "win32":
                import msvcrt
                if os.fstat(fd).st_size == 0:
                    os.write(fd, b"\0")
                os.lseek(fd, 0, os.SEEK_SET)
                while True:
                    try:
                        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        time.sleep(0.05)
                try:
                    yield
                finally:
                    os.lseek(fd, 0, os.SEEK_SET)
                    with contextlib.suppress(OSError):
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def token(force: bool = False) -> str:
    """A valid access token, refreshed when it is about to expire (or was refused: `force`)."""
    r = record()
    if not r.get("refresh_token"):
        raise AuthError("not signed in to ChatGPT: run `daex login chatgpt`", signed_out=True)
    if not force and r.get("access_token") and float(r.get("expires_at") or 0) - time.time() > EARLY:
        return str(r["access_token"])
    seen = r.get("access_token")
    with _locked():
        r = record()  # another process may have refreshed while this one waited
        fresh = float(r.get("expires_at") or 0) - time.time() > EARLY
        if r.get("access_token") and fresh and (not force or r.get("access_token") != seen):
            return str(r["access_token"])
        if not r.get("refresh_token"):
            raise AuthError("not signed in to ChatGPT: run `daex login chatgpt`", signed_out=True)
        issuer = str(r.get("issuer") or ISSUER)
        try:
            tokens = _post_form(f"{issuer}/api/accounts/oauth/token", {
                "grant_type": "refresh_token", "client_id": r["client_id"],
                "refresh_token": r["refresh_token"], "resource": RESOURCE})
        except AuthError as exc:
            if exc.signed_out:  # spent, revoked or expired: only a new sign-in helps
                _forget_tokens()
                raise AuthError(f"the ChatGPT sign-in ended ({exc}): run `daex login chatgpt`",
                                signed_out=True) from None
            raise
        return str(_keep(issuer, str(r["client_id"]), tokens)["access_token"])


def _forget_tokens() -> None:
    """Signed out: the tokens go; the registration (client id) and host id stay, as OpenAI asks."""
    r = record()
    keep = {k: r[k] for k in ("issuer", "client_id", "ext_agent_host_id") if k in r}
    _write(auth_file(), keep)


def logout() -> bool:
    """Revoke the refresh token at OpenAI (best effort), then forget the tokens here."""
    r = record()
    revoked = False
    if r.get("refresh_token"):
        issuer = str(r.get("issuer") or ISSUER)
        try:
            with urllib.request.urlopen(f"{issuer}/.well-known/openid-configuration", timeout=15) as resp:
                endpoint = json.load(resp).get("revocation_endpoint")
            if endpoint:
                _post_form(endpoint, {"token": r["refresh_token"], "token_type_hint": "refresh_token",
                                      "client_id": r.get("client_id")})
                revoked = True
        except (AuthError, OSError, ValueError):
            pass
    _forget_tokens()
    return revoked


if __name__ == "__main__":
    import sys

    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "login":
        print(json.dumps(login(on_url=lambda u: print(f"Open this to sign in:\n{u}\n", flush=True))))
    elif cmd == "logout":
        print("revoked" if logout() else "signed out here")
    else:
        print(json.dumps(status()))
