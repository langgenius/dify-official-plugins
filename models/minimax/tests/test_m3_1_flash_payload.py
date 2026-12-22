import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from models.llm._functional import generation_options, resolve_model_name  # noqa: E402


def test_flash_alias() -> None:
    assert resolve_model_name("minimax-m3.1-flash") == "MiniMax-M3.1-Flash"


def test_flash_yaml_has_effort_and_no_sampling() -> None:
    model_file = Path(__file__).parent.parent / "models" / "llm" / "minimax-m3.1-flash.yaml"
    model_schema = yaml.safe_load(model_file.read_text(encoding="utf-8"))
    rules = {rule["name"]: rule for rule in model_schema["parameter_rules"]}

    assert model_schema["model"] == "minimax-m3.1-flash"
    assert "vision" in model_schema["features"]
    assert rules["effort"]["options"] == ["low", "medium", "high", "xhigh", "max"]
    assert "temperature" not in rules
    assert "thinking" not in rules


def test_flash_effort_defaults_to_max() -> None:
    assert generation_options({"effort": "low"}, "MiniMax-M3.1-Flash").effort == "low"
    assert generation_options({"effort": "none"}, "MiniMax-M3.1-Flash").effort == "max"
    assert generation_options({}, "MiniMax-M3.1-Flash").effort == "max"
    assert generation_options({}, "MiniMax-M3.1-Flash").exclude_reasoning_tokens is True


def test_m4_is_adaptive_with_max_default_effort() -> None:
    from models.llm._functional import normalize_thinking_payload

    assert generation_options({}, "MiniMax-M4").effort == "max"
    assert generation_options({"effort": "low"}, "MiniMax-M4").effort == "low"
    assert normalize_thinking_payload(thinking=None, thinking_budget=1024, request_model="MiniMax-M4") == {
        "type": "adaptive"
    }


@pytest.mark.parametrize(
    ("model", "api_id"),
    [("minimax-m4-highspeed", "MiniMax-M4-Highspeed"), ("minimax-m3.1-flash", "MiniMax-M3.1-Flash")],
)
def test_adaptive_messages_request(model, api_id):
    from unittest.mock import patch

    from dify_plugin.entities.model.message import UserPromptMessage
    from models.llm.llm import MinimaxLargeLanguageModel

    llm = MinimaxLargeLanguageModel(model_schemas=[])
    with patch("models.llm.llm.Anthropic") as client:
        llm._chat_generate(
            model=model,
            credentials={"minimax_api_key": "test-key"},
            prompt_messages=[UserPromptMessage(content="hello")],
            model_parameters={"thinking": False, "temperature": 0.3, "max_tokens": 2048},
            stream=True,
        )
    request = client.return_value.messages.create.call_args.kwargs
    assert request["model"] == api_id
    assert request["thinking"] == {"type": "adaptive"}
    assert request["output_config"] == {"effort": "max"}
    assert request["max_tokens"] == 2048
    assert "temperature" not in request


def test_m3_messages_omit_disabled_thinking_and_unsupported_parameters():
    from unittest.mock import patch

    from dify_plugin.entities.model.message import UserPromptMessage
    from models.llm.llm import MinimaxLargeLanguageModel

    llm = MinimaxLargeLanguageModel(model_schemas=[])
    with patch("models.llm.llm.Anthropic") as client:
        llm._chat_generate(
            model="minimax-m3",
            credentials={"minimax_api_key": "test-key"},
            prompt_messages=[UserPromptMessage(content="hello")],
            model_parameters={"thinking": "disabled", "temperature": 0.3, "top_p": 0.8, "effort": "high"},
            stream=True,
        )
    request = client.return_value.messages.create.call_args.kwargs
    assert request["max_tokens"] == 131072
    assert {"temperature", "top_p", "thinking", "output_config"}.isdisjoint(request)
