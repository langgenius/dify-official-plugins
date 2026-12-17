import json
from types import SimpleNamespace

import httpx2
import pytest
from dify_plugin.entities.model.message import UserPromptMessage

from models.llm import llm


@pytest.mark.parametrize(
    "settings,limit,effort",
    [
        ({}, 65536, "high"),
        ({"effort": "none"}, 8192, None),
        ({"effort": "max"}, 131072, "max"),
        ({"effort": "low", "max_tokens": 512}, 512, "low"),
    ],
)
@pytest.mark.parametrize(
    "endpoint,key",
    [("https://api.minimax.cn", "subscription-key"), ("https://api.minimax.io", "api-key")],
)
@pytest.mark.parametrize("stream", [False, True])
def test_deepseek_flash_messages(monkeypatch, settings, limit, effort, endpoint, key, stream):
    sent = []

    def respond(request):
        assert str(request.url) == endpoint + "/anthropic/v1/messages"
        assert request.headers["authorization"] == f"Bearer {key}"
        sent.append(json.loads(request.content))
        events = [
            {
                "type": "message_start",
                "message": {
                    "type": "message",
                    "id": "msg",
                    "model": "DeepSeek-Flash",
                    "role": "assistant",
                    "content": [],
                    "usage": {"input_tokens": 3, "output_tokens": 0},
                },
            },
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "OK"},
            },
            {"type": "content_block_stop", "index": 0},
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                "usage": {"output_tokens": 1},
            },
            {"type": "message_stop"},
        ]
        return httpx2.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            text="".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events),
        )

    def client(**kwargs):
        return llm.anthropic.Anthropic(
            **kwargs,
            http_client=httpx2.Client(transport=httpx2.MockTransport(respond)),
            max_retries=0,
        )

    monkeypatch.setattr(llm, "Anthropic", client)
    monkeypatch.setattr("dify_plugin.get_current_session", lambda: SimpleNamespace(app_id="app"))
    model = llm.MinimaxLargeLanguageModel([])
    params = {"temperature": 0, "top_p": 0.96, **settings}
    result = model._invoke(
        model="deepseek-flash",
        credentials={
            "minimax_api_key": key,
            "endpoint_url": endpoint,
            "enable_request_metadata": "enabled",
        },
        prompt_messages=[UserPromptMessage(content="Hi")],
        model_parameters=params,
        stream=stream,
    )
    if stream:
        chunks = list(result)
        assert "".join(chunk.delta.message.content for chunk in chunks) == "OK"
        usage = chunks[-1].delta.usage
    else:
        assert result.message.content == "OK"
        usage = result.usage
    assert usage.total_tokens == 4
    [request] = sent
    assert request["model"] == "DeepSeek-Flash"
    assert request["max_tokens"] == limit
    assert request["metadata"] == {"dify_app_id": "app", "dify_source": "dify"}
    if effort:
        assert request["thinking"] == {"type": "adaptive"}
        assert request["output_config"] == {"effort": effort}
        assert request["top_p"] == 0.96
        assert "temperature" not in request
    else:
        assert request["thinking"] == {"type": "disabled"}
        assert "output_config" not in request
        assert request["temperature"] == 0
        assert "top_p" not in request
    assert params == {"temperature": 0, "top_p": 0.96, **settings}
