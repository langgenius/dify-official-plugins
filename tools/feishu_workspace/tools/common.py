"""Base class and small parsers shared by every tool."""

import json
import re
import urllib.parse
from collections.abc import Generator
from datetime import datetime, timezone
from typing import Any, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dify_plugin.entities.tool import ToolInvokeMessage

from tools.feishu_client import FeishuContext, FeishuError, connect
from tools.outputs import with_outputs


class FeishuTool:
    """
    Mixin for the Feishu tools: ``class XTool(FeishuTool, Tool)``. It is deliberately not a Tool
    subclass itself: the plugin SDK loads exactly one Tool subclass from each tool file, and this
    class is imported into every one of them.

    Subclasses implement ``run(ctx, params)``. Getting a token (or handing out the sign-in
    link), turning FeishuError into a message, and the output variables are handled here.
    """

    # Set on tools whose API only accepts a person's token (not the app's tenant_access_token).
    user_only = False

    @with_outputs
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        ctx = yield from connect(self)
        if ctx is None:
            return
        if self.user_only and ctx.identity != "user":
            yield self.create_text_message(
                "This tool acts as a person and does not work with the 'App identity' credential. "
                "Use the 'Each user signs in' or OAuth credential instead."
            )
            return
        try:
            yield from self.run(ctx, tool_parameters)
        except FeishuError as e:
            yield self.create_text_message(str(e))

    def run(self, ctx: FeishuContext, p: Mapping[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        raise NotImplementedError

    def done(self, text: str, data: Any = None, **outputs: Any) -> Generator[ToolInvokeMessage, None, None]:
        """Finish successfully: set the output variables, then the text (and JSON) result."""
        self._out.update(outputs, success=True)
        yield self.create_text_message(text)
        if data is not None:
            yield self.create_json_message(data if isinstance(data, dict) else {"items": data})


# ── parsers ───────────────────────────────────────────────────────────

_TOKEN = re.compile(r"^[A-Za-z0-9_-]{6,64}$")


def doc_token(value: str, kinds: tuple[str, ...]) -> tuple[str, str | None]:
    """
    Accept a bare token or a Feishu / Lark URL such as https://x.feishu.cn/docx/<token> or /wiki/<token>.
    Returns (token, kind found in the URL or None for a bare token).
    """
    value = (value or "").strip()
    if value.startswith(("http://", "https://")):
        parts = [p for p in urllib.parse.urlparse(value).path.split("/") if p]
        for i, part in enumerate(parts[:-1]):
            if part in kinds:
                return _checked(parts[i + 1]), part
        raise FeishuError(f"Could not find a {' / '.join(kinds)} token in the URL {value}.")
    return _checked(value), None


def _checked(token: str) -> str:
    if not _TOKEN.match(token):
        raise FeishuError(f"'{token}' does not look like a Feishu token or ID.")
    return token


def url_query(value: str, name: str) -> str | None:
    value = (value or "").strip()
    if not value.startswith(("http://", "https://")):
        return None
    return (urllib.parse.parse_qs(urllib.parse.urlparse(value).query).get(name) or [None])[0]


def parse_time(value: Any, tz_name: str | None = None) -> int:
    """
    Unix seconds from ISO 8601 ('2026-11-14T10:00', '2026-11-14 10:00+09:00', '2026-11-14')
    or epoch seconds / milliseconds. Times without an offset are read in ``tz_name`` (default UTC).
    """
    text = str(value or "").strip()
    if not text:
        raise FeishuError("A time is required.")
    if text.isdigit():
        number = int(text)
        return number // 1000 if number > 10**11 else number
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as e:
        raise FeishuError(f"Could not read the time '{text}'. Use ISO 8601, e.g. 2026-11-14T10:00:00+09:00.") from e
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=zone(tz_name))
    return int(moment.timestamp())


def zone(tz_name: str | None):
    if not (tz_name or "").strip():
        return timezone.utc
    try:
        return ZoneInfo(tz_name.strip())
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise FeishuError(f"Unknown time zone '{tz_name}'. Use an IANA name such as Asia/Shanghai.") from e


def iso(seconds: Any, tz_name: str | None = None) -> str:
    try:
        return datetime.fromtimestamp(int(seconds), zone(tz_name)).isoformat()
    except (TypeError, ValueError):
        return ""


def json_param(value: Any, name: str, kind: type) -> Any:
    if isinstance(value, kind):
        return value
    try:
        parsed = json.loads(str(value or ""))
    except ValueError as e:
        raise FeishuError(f"{name} must be valid JSON: {e}") from e
    if not isinstance(parsed, kind):
        raise FeishuError(f"{name} must be a JSON {'object' if kind is dict else 'array'}.")
    return parsed
