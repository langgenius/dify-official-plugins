from dify_plugin import Tool
from tools.common import FeishuTool
from tools.feishu_client import feishu_request


class CurrentUserTool(FeishuTool, Tool):
    """Who the tools act as. In 'Each user signs in' mode this is also how a user signs in up front."""

    def run(self, ctx, p):
        if ctx.identity == "app":
            yield from self.done("The tools act as the Feishu app (bot), not as a person.", identity="app")
            return
        data = feishu_request(ctx, "GET", "/open-apis/authen/v1/user_info")
        name = data.get("name") or data.get("en_name") or ""
        email = data.get("enterprise_email") or data.get("email") or ""
        info = {"name": name, "email": email, "open_id": data.get("open_id", ""), "union_id": data.get("union_id", "")}
        yield from self.done(
            f"Signed in to Feishu as {name}{f' <{email}>' if email else ''} (open_id {info['open_id']}).",
            info,
            identity="user",
            **info,
        )
