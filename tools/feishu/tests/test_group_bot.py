import json
from unittest.mock import patch

import httpx
import pytest
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin.errors.model import InvokeError

from tools import group_bot
from tools.feishu_group_bot import FeishuGroupBotTool
from tools.feishu_group_bot_card import FeishuGroupBotCardTool

KEY = "0b1c9b6e-3f0a-4b8e-9b1e-2f4d5a6b7c8d"
CARD = {"schema": "2.0", "body": {"elements": [{"tag": "markdown", "content": "好"}]}}
OK = httpx.Response(200, json={"code": 0, "msg": "success"})


def run(tool_class, parameters, reply):
    """The tool's text, its variables, and the request it sent."""
    tool = tool_class.__new__(tool_class)
    tool.response_type = ToolInvokeMessage
    with patch.object(httpx, "post", side_effect=[reply]) as post:
        text, *variables = tool._invoke({"hook_key": KEY, **parameters})
    return text.message.text, {v.message.variable_name: v.message.variable_value for v in variables}, post


def test_text_without_a_secret_is_sent_as_before():
    text, variables, post = run(FeishuGroupBotTool, {"content": "hi"}, OK)
    assert text == "Text message sent successfully"
    assert variables == {"success": True, "error": ""}
    assert post.call_args.args == (f"https://open.feishu.cn/open-apis/bot/v2/hook/{KEY}",)
    assert post.call_args.kwargs["json"] == {"msg_type": "text", "content": {"text": "hi"}}


def test_sign():
    # As `printf '' | openssl dgst -sha256 -hmac $'1700000000\nsecret' -binary | base64` gives it.
    assert group_bot.sign("secret", 1700000000) == "fiWS2+gh28DOydAv7hzONH/mDn9+b1Y4Y5ivXWXy8vA="


@pytest.mark.parametrize("card", [CARD, json.dumps(CARD)], ids=["object", "json"])
def test_signed_card(card):
    with patch.object(group_bot.time, "time", return_value=1700000000.9):
        text, _, post = run(FeishuGroupBotCardTool, {"card": card, "sign_secret": "secret"}, OK)
    assert text == "Card sent successfully"
    assert post.call_args.kwargs["json"] == {
        "timestamp": "1700000000",
        "sign": "fiWS2+gh28DOydAv7hzONH/mDn9+b1Y4Y5ivXWXy8vA=",
        "msg_type": "interactive",
        "card": CARD,
    }


@pytest.mark.parametrize(
    ("reply", "error"),
    [
        # Feishu refuses with status 200 as well as with 400.
        (httpx.Response(200, json={"code": 19021, "msg": "sign match fail"}), "code: 19021, message: sign match fail"),
        (httpx.Response(400, json={"code": 9499, "msg": "Bad Request"}), "code: 9499, message: Bad Request"),
        (httpx.Response(502, text="<html>"), "status code: 502, response: <html>"),
        (httpx.Response(200, json=[]), "Unexpected answer"),
        (httpx.ConnectError("reset"), "could not be reached: reset"),
    ],
)
def test_refused(reply, error):
    text, variables, _ = run(FeishuGroupBotTool, {"content": "hi"}, reply)
    assert error in text
    assert variables == {"success": False, "error": text}
    with pytest.raises(InvokeError, match="Feishu"):
        run(FeishuGroupBotTool, {"content": "hi", "fail_on_error": True}, reply)


@pytest.mark.parametrize(
    ("tool_class", "parameters", "error"),
    [
        (FeishuGroupBotTool, {"content": ""}, "Invalid parameter content"),
        (FeishuGroupBotTool, {"content": "hi", "hook_key": "x"}, "Invalid parameter hook_key"),
        (FeishuGroupBotCardTool, {"card": "{"}, "not valid JSON"),
        (FeishuGroupBotCardTool, {"card": "[]"}, "must be a JSON object"),
        (FeishuGroupBotCardTool, {}, "Invalid parameter card"),
    ],
)
def test_invalid_input_is_not_sent(tool_class, parameters, error):
    _, variables, post = run(tool_class, parameters, OK)
    assert error in variables["error"]
    assert not post.called
