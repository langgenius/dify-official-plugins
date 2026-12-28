import html
import json
import time
import urllib.parse
from collections.abc import Mapping

from dify_plugin import Endpoint
from werkzeug import Request, Response

from tools.user_auth import code_key, is_valid_start, is_valid_state, signin_key, start_key

_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>body{{font-family:system-ui,sans-serif;max-width:32rem;margin:15vh auto;padding:0 1rem;color:#1f2937}}
h1{{font-size:1.4rem}}p{{line-height:1.6}}
.note{{border-left:3px solid #d97706;padding-left:.75rem;color:#4b5563}}</style></head>
<body><h1>{title}</h1><p>{message}</p>{extra}</body></html>"""

_NOT_YOU = (
    '<p class="note">Only continue if you started this sign-in yourself from your own Dify chat. '
    'If someone else sent you this link, <a href="{cancel}">cancel this sign-in</a> now.</p>'
)


def _page(title: str, message: str, status: int = 200, extra: str = "") -> Response:
    body = _PAGE.format(title=html.escape(title), message=html.escape(message), extra=extra)
    return Response(body, status=status, content_type="text/html; charset=utf-8")


class SignInCallbackEndpoint(Endpoint):
    """
    OAuth redirect URI for per-user Kling AI sign-in (PKCE S256).
    Short links (``?start=...``) redirect to Kling's authorization page; the callback
    stores the one-time authorization ``code`` under ``state`` for the tool to redeem.
    """

    def _invoke(self, r: Request, values: Mapping, settings: Mapping) -> Response:
        if "start" in r.args:
            return self._start(r.args.get("start", ""))

        state = r.args.get("state", "")
        if not is_valid_state(state) or not self.session.storage.exist(signin_key(state)):
            return _page(
                "Sign-in link not recognized",
                "This sign-in link is invalid or was already used. Return to Dify and ask again for a new link.",
                400,
            )

        issued = json.loads(self.session.storage.get(signin_key(state)))
        if issued.get("expires_at", 0) < time.time():
            return _page("Sign-in link expired", "Return to Dify and ask again for a new sign-in link.", 400)

        if r.args.get("cancel"):
            self.session.storage.set(
                code_key(state),
                json.dumps({"error": "the user cancelled the sign-in"}).encode(),
            )
            return _page("Sign-in cancelled", "Your Kling AI account was not connected. You can close this tab.")

        error = r.args.get("error")
        if error:
            reason = r.args.get("error_description") or error
            self.session.storage.set(code_key(state), json.dumps({"error": reason[:500]}).encode())
            return _page("Sign-in failed", f"Kling AI reported: {reason}. Return to Dify to try again.", 400)

        code = r.args.get("code")
        if not code:
            return _page("Sign-in failed", "Kling AI did not return an authorization code.", 400)

        self.session.storage.set(code_key(state), json.dumps({"code": code}).encode())
        cancel = "?" + urllib.parse.urlencode({"state": state, "cancel": "1"})
        return _page(
            "Signed in to Kling AI",
            "Return to your Dify chat now and confirm you are done to finish connecting your session. "
            "You can close this tab.",
            extra=_NOT_YOU.format(cancel=html.escape(cancel)),
        )

    def _start(self, start: str) -> Response:
        storage = self.session.storage
        if not is_valid_start(start) or not storage.exist(start_key(start)):
            return _page(
                "Sign-in link not recognized",
                "This sign-in link is invalid or was already used. Return to Dify and ask again for a new link.",
                400,
            )
        state = json.loads(storage.get(start_key(start))).get("state", "")
        if not is_valid_state(state) or not storage.exist(signin_key(state)):
            return _page(
                "Sign-in link not recognized",
                "This sign-in link was already used. Return to Dify and ask again for a new link.",
                400,
            )
        issued = json.loads(storage.get(signin_key(state)))
        if issued.get("expires_at", 0) < time.time() or not issued.get("url"):
            return _page("Sign-in link expired", "Return to Dify and ask again for a new sign-in link.", 400)
        return Response(status=302, headers={"Location": issued["url"], "Cache-Control": "no-store"})
