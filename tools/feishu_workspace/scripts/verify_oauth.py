"""
Check the plugin's Feishu / Lark sign-in against the real open platform, without Dify.

It drives the plugin's own code (tools/user_auth.py, tools/feishu_client.py and the
endpoints/signin_callback.py endpoint) with an in-memory storage, and serves the callback
endpoint on this machine, so the only thing that is not the plugin is Dify itself.

Steps:
  1. app identity: get a tenant_access_token with the App ID / App Secret
  2. per-user sign-in: print the short link, wait for you to sign in in the browser,
     redeem the code (PKCE), check the granted scopes and read user_info
  3. probe one read-only API per scope group (failures are reported, not fatal)
  4. refresh: force the access token to expire and refresh it; check the refresh token rotates
  5. reuse the old refresh token once, to see whether Feishu treats it as single-use
  6. sign out

Nothing is written to disk and no token or secret is printed (only masked prefixes).

Usage (from the plugin folder):
  export FEISHU_APP_ID=cli_xxx
  read -rs FEISHU_APP_SECRET && export FEISHU_APP_SECRET   # typed, not kept in shell history
  .venv/bin/python scripts/verify_oauth.py

Optional environment:
  FEISHU_REGION    feishu (default) or lark
  FEISHU_SCOPES    space-separated user scopes to request; blank = the plugin's full default set.
                   Start small, e.g. "contact:user.base:readonly", if the app does not have every scope yet.
  FEISHU_PORT      local callback port (default 8765). The app's Redirect URLs must contain
                   http://127.0.0.1:<port>/feishu/callback
  FEISHU_NO_BROWSER=1  only print the link, do not try to open a browser
"""

import os
import sys
import threading
import time
import webbrowser
from pathlib import Path
from types import SimpleNamespace

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN_ROOT))

from werkzeug.serving import make_server  # noqa: E402
from werkzeug.wrappers import Request  # noqa: E402

from endpoints.signin_callback import SignInCallbackEndpoint  # noqa: E402
from tools import user_auth  # noqa: E402
from tools.feishu_client import FeishuContext, FeishuError, feishu_request, tenant_access_token  # noqa: E402

SIGN_IN_TIMEOUT = 15 * 60
USER_ID = "verify-script-user"

# One harmless read per scope group: (label, scope that must be granted, method, path, params).
PROBES = [
    ("Drive: root folder", "drive:drive", "GET", "/open-apis/drive/explorer/v2/root_folder/meta", None),
    ("Docs search", "search:docs:read", "POST", "/open-apis/suite/docs-api/search/object", {"search_key": "", "count": 1}),
    ("Wiki: spaces", "wiki:wiki", "GET", "/open-apis/wiki/v2/spaces", {"page_size": 1}),
    ("IM: chats", "im:chat:readonly", "GET", "/open-apis/im/v1/chats", {"page_size": 1}),
    ("Calendar: list", "calendar:calendar", "GET", "/open-apis/calendar/v4/calendars", {"page_size": 50}),
    ("Tasks: list", "task:task:read", "GET", "/open-apis/task/v2/tasks", {"page_size": 1}),
]


class MemoryStorage:
    def __init__(self):
        self.data: dict[str, bytes] = {}

    def set(self, key, val):
        self.data[key] = val

    def get(self, key):
        return self.data[key]

    def exist(self, key):
        return key in self.data

    def delete(self, key):
        self.data.pop(key, None)


def mask(value: str | None) -> str:
    if not value:
        return "(none)"
    return f"{value[:6]}…({len(value)} chars)"


results: list[tuple[str, str, str]] = []


def record(step: str, ok: bool | None, detail: str = "") -> None:
    status = "PASS" if ok else ("SKIP" if ok is None else "FAIL")
    results.append((step, status, detail))
    print(f"  [{status}] {step}" + (f": {detail}" if detail else ""), flush=True)


def env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def serve_callback(storage: MemoryStorage, port: int):
    endpoint = SignInCallbackEndpoint(SimpleNamespace(storage=storage))

    def app(environ, start_response):
        request = Request(environ)
        if request.path != user_auth.CALLBACK_PATH:
            start_response("404 Not Found", [("Content-Type", "text/plain")])
            return [b"not found"]
        return endpoint.invoke(request, {}, {})(environ, start_response)

    server = make_server("127.0.0.1", port, app)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main() -> int:
    app_id, app_secret = env("FEISHU_APP_ID"), env("FEISHU_APP_SECRET")
    if not app_id or not app_secret:
        print("Set FEISHU_APP_ID and FEISHU_APP_SECRET first (see the top of this file).")
        return 2
    region = env("FEISHU_REGION", "feishu").lower()
    port = int(env("FEISHU_PORT", "8765"))
    redirect_uri = f"http://127.0.0.1:{port}{user_auth.CALLBACK_PATH}"
    credentials = {
        "auth_mode": "per_user",
        "region": region,
        "client_id": app_id,
        "client_secret": app_secret,
        "redirect_uri": redirect_uri,
        "scopes": env("FEISHU_SCOPES"),
    }
    try:
        accounts_host, api_host = user_auth.region_hosts(region)
    except user_auth.UserAuthError as e:
        print(e)
        return 2

    print(f"Region {region}: sign-in {accounts_host}, API {api_host}")
    print(f"App ID {app_id}, App Secret {mask(app_secret)}")
    print(f"Callback {redirect_uri}  (must be in the app's Redirect URLs)")
    print(f"Scopes requested: {user_auth.scope(credentials)}\n")

    # ── 1. app identity ─────────────────────────────────────────────
    print("1. App identity (tenant_access_token)")
    try:
        token = tenant_access_token({**credentials, "auth_mode": "app"})
        record("tenant_access_token", True, mask(token))
    except FeishuError as e:
        record("tenant_access_token", False, str(e))
        print("\nThe App ID / App Secret were rejected; nothing else can work. Stopping.")
        return 1

    # ── 2. per-user sign-in ─────────────────────────────────────────
    print("\n2. Per-user sign-in")
    storage = MemoryStorage()
    server = serve_callback(storage, port)
    try:
        sign_in = user_auth.UserSignIn(credentials, USER_ID, storage)
        try:
            sign_in.access_token()
            record("first call asks for sign-in", False, "got a token without signing in")
            return 1
        except user_auth.SignInRequired as e:
            link = str(e).rsplit("\n", 1)[-1]
            record("first call asks for sign-in", True, "short link issued")
        print(f"\n  Open this link and sign in with your {user_auth.PRODUCT} account:\n\n    {link}\n")
        if env("FEISHU_NO_BROWSER") != "1":
            webbrowser.open(link)

        pending = sign_in.store.load("pending")
        deadline = time.time() + SIGN_IN_TIMEOUT
        while not storage.exist(user_auth.code_key(pending["state"])):
            if time.time() > deadline:
                record("browser came back to the callback", False, "timed out after 15 minutes")
                return 1
            time.sleep(1)
        record("browser came back to the callback", True)

        try:
            access = sign_in.access_token()
        except (user_auth.SignInRequired, user_auth.UserAuthError) as e:
            record("redeem code (PKCE) + scope check", False, str(e))
            return 1
        stored = sign_in.store.load("token")
        record(
            "redeem code (PKCE) + scope check",
            True,
            f"access {mask(access)}, expires in {int(stored['expires_at'] - time.time())}s, "
            f"refresh {mask(stored.get('refresh_token'))}"
            + (
                f", refresh expires in {int(stored['refresh_expires_at'] - time.time())}s"
                if stored.get("refresh_expires_at")
                else ""
            ),
        )
        if not stored.get("refresh_token"):
            record("offline_access gave a refresh token", False, "no refresh_token: enable offline_access for the app")
        else:
            record("offline_access gave a refresh token", True)
        record("signed-in account (user_info)", bool(sign_in.just_signed_in), sign_in.just_signed_in or "")

        # ── 3. API probes ───────────────────────────────────────────
        print("\n3. One read-only call per scope group")
        requested = set(user_auth.scope(credentials).split())
        ctx = FeishuContext(access, api_host, "user", sign_in)
        for label, needed, method, path, params in PROBES:
            if needed not in requested:
                record(label, None, f"{needed} not requested")
                continue
            try:
                if method == "GET":
                    feishu_request(ctx, method, path, params=params)
                else:
                    feishu_request(ctx, method, path, json_body=params)
                record(label, True)
            except FeishuError as e:
                record(label, False, str(e))

        # ── 4. refresh ──────────────────────────────────────────────
        print("\n4. Refresh")
        old_refresh = stored.get("refresh_token")
        if not old_refresh:
            record("refresh", None, "no refresh token")
        else:
            sign_in.store.save("token", {**stored, "expires_at": 0})
            try:
                refreshed = sign_in.access_token()
                new = sign_in.store.load("token")
                record("refresh access token", refreshed != access, f"new access {mask(refreshed)}")
                record(
                    "refresh token rotated",
                    new.get("refresh_token") != old_refresh,
                    f"new refresh {mask(new.get('refresh_token'))}",
                )
                ctx = FeishuContext(refreshed, api_host, "user", sign_in)
                info = feishu_request(ctx, "GET", "/open-apis/authen/v1/user_info")
                record("refreshed token works", bool(info.get("open_id")))
            except (user_auth.SignInRequired, user_auth.UserAuthError, FeishuError) as e:
                record("refresh access token", False, str(e))

            # ── 5. single use ───────────────────────────────────────
            print("\n5. Reuse the old refresh token once (expected: rejected)")
            try:
                user_auth.token_request(
                    region,
                    {
                        "grant_type": "refresh_token",
                        "refresh_token": old_refresh,
                        "client_id": app_id,
                        "client_secret": app_secret,
                    },
                )
                record("old refresh token rejected", False, "Feishu accepted it again: refresh tokens are NOT single-use")
            except user_auth.UserAuthError as e:
                record("old refresh token rejected", True, f"HTTP {e.status}, error={e.error}: {e}")

        # ── 6. sign out ─────────────────────────────────────────────
        print("\n6. Sign out")
        record("sign out", sign_in.sign_out() and sign_in.store.load("token") is None)
    finally:
        server.shutdown()

    failed = [r for r in results if r[1] == "FAIL"]
    print("\nSummary")
    for step, status, _ in results:
        print(f"  {status:4}  {step}")
    print(f"\n{len(failed)} failed, {sum(r[1] == 'PASS' for r in results)} passed, "
          f"{sum(r[1] == 'SKIP' for r in results)} skipped.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
