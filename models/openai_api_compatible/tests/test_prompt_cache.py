import json
from unittest.mock import patch

import pytest
from dify_plugin.entities.model.message import UserPromptMessage

from models.llm.llm import OpenAILargeLanguageModel


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        ({}, None),
        ({"prompt_cache": "off"}, None),
        ({"prompt_cache": "auto"}, {"type": "ephemeral"}),
        ({"prompt_cache": "auto_1h"}, {"type": "ephemeral", "ttl": "1h"}),
        ({"prompt_cache": "auto", "mode": "completion"}, None),
    ],
)
@pytest.mark.parametrize("stream", [False, True])
def test_prompt_cache_on_outgoing_requests(settings, expected, stream):
    model = OpenAILargeLanguageModel(model_schemas=[])
    credentials = {"endpoint_url": "https://gateway.example/v1", "mode": "chat", **settings}

    with patch("requests.post") as post:
        post.return_value.status_code = 200
        post.return_value.json.return_value = {
            "choices": [{"message": {"content": "Hi"}, "text": "Hi"}],
            "usage": {"prompt_tokens": 2, "completion_tokens": 1},
        }
        post.return_value.encoding = "utf-8"
        post.return_value.headers = {"Content-Type": "text/event-stream"}
        post.return_value.iter_content.return_value = [
            b'data: {"choices":[],"usage":{"prompt_tokens":2,"completion_tokens":1}}\n\n',
            b"data: [DONE]\n\n",
        ]
        list(
            model.invoke(
                model="test-model",
                credentials=credentials,
                prompt_messages=[UserPromptMessage(content="Hello")],
                model_parameters={"extra_headers": '{"x-session-id": "conversation-1"}'},
                stream=stream,
                user="user-42",
            )
        )

    request = post.call_args.kwargs
    body = json.loads(request["data"])
    if expected is None:
        assert "cache_control" not in body
    else:
        assert body["cache_control"] == expected
    assert request["headers"]["x-session-id"] == "conversation-1"
    assert body["user"] == "user-42"
    assert "session_id" not in body
