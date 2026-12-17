from types import SimpleNamespace
from unittest.mock import Mock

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
@pytest.mark.parametrize("endpoint", ["https://api.minimax.cn", "https://api.minimax.io"])
def test_deepseek_flash_messages(monkeypatch, settings, limit, effort, endpoint):
    client = Mock()
    monkeypatch.setattr(llm, "Anthropic", client)
    monkeypatch.setattr("dify_plugin.get_current_session", lambda: SimpleNamespace(app_id="app"))
    model = llm.MinimaxLargeLanguageModel([])
    params = {"temperature": 0, "top_p": 0.96, **settings}
    model._invoke(
        model="deepseek-flash",
        credentials={
            "minimax_api_key": "test-key",
            "endpoint_url": endpoint,
            "enable_request_metadata": "enabled",
        },
        prompt_messages=[UserPromptMessage(content="Hi")],
        model_parameters=params,
        stream=True,
    )
    assert client.call_args.kwargs["base_url"] == endpoint + "/anthropic"
    request = client.return_value.messages.create.call_args.kwargs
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
