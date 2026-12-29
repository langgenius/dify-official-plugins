from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml
from dify_plugin.entities.model import AIModelEntity
from dify_plugin.entities.model.message import UserPromptMessage
from google.genai import types

from models.llm.llm import GoogleLargeLanguageModel


@pytest.fixture
def llm():
    catalog = Path(__file__).parents[1] / "llm"
    return GoogleLargeLanguageModel(
        [
            AIModelEntity(**yaml.safe_load((catalog / f"{name}.yaml").read_text()))
            for name in (
                "gemini-flash-latest",
                "gemini-flash-lite-latest",
                "gemini-3.8-flash",
                "gemini-3.5-flash-lite",
            )
        ]
    )


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "alias,version,priced_as",
    [
        ("gemini-flash-latest", "gemini-3.8-flash", "gemini-3.8-flash"),
        ("gemini-flash-lite-latest", "models/gemini-3.5-flash-lite", "gemini-3.5-flash-lite"),
        ("gemini-flash-latest", "gemini-unknown", None),
        ("gemini-flash-lite-latest", None, None),
        ("gemini-flash-latest", "gemini-flash-latest", None),
        ("gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-3.8-flash"),
    ],
)
def test_flash_usage_tracks_returned_version_only_for_aliases(
    llm, monkeypatch, stream, alias, version, priced_as
):
    client = Mock()
    monkeypatch.setattr("models.llm.llm.genai.Client", lambda **kwargs: client)
    terminal = types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(role="model", parts=[types.Part(text="OK")]),
                finish_reason=types.FinishReason.STOP,
            )
        ],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=100, candidates_token_count=8, thoughts_token_count=2
        ),
    )
    if stream:
        generate = client.models.generate_content_stream
        generate.return_value = iter(
            [types.GenerateContentResponse(model_version=version), terminal]
        )
    else:
        generate = client.models.generate_content
        terminal.model_version = version
        generate.return_value = terminal

    chunks = list(
        llm.invoke(
            model=alias,
            credentials={"google_api_key": "test"},
            prompt_messages=[UserPromptMessage(content="Hello")],
            model_parameters={"service_tier": "flex", "temperature": 1, "thinking_budget": 8192},
            stream=stream,
        )
    )
    assert generate.call_args.kwargs["model"] == chunks[-1].model == alias
    config = generate.call_args.kwargs["config"]
    assert config.temperature is None
    assert config.thinking_config.thinking_budget is None
    usage = chunks[-1].delta.usage
    assert usage.total_tokens == 110
    if priced_as:
        price = llm.get_model_schema(priced_as).pricing
        assert usage.total_price == (100 * price.input + 10 * price.output) * price.unit * Decimal(
            "0.5"
        )
    else:
        assert usage.total_price == 0


@pytest.mark.parametrize("name", ["gemini-flash-latest", "gemini-flash-lite-latest"])
def test_alias_defaults_are_independent_of_a_specific_flash_generation(llm, name):
    schema = llm.get_model_schema(name)
    assert schema.pricing is None
    rules = {rule.name: rule for rule in schema.parameter_rules}
    assert (
        not {"temperature", "top_p", "thinking_level", "thinking_budget", "thinking_mode"}
        & rules.keys()
    )
    assert rules["service_tier"].default is None
