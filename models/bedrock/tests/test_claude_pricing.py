import importlib
from types import SimpleNamespace
from unittest.mock import patch

import pytest

llm_mod = importlib.import_module("models.llm.llm")
model_ids = importlib.import_module("models.llm.model_ids")
Model = llm_mod.BedrockLargeLanguageModel

# USD per 1M tokens (input, output), global endpoint.
# https://platform.claude.com/docs/en/about-claude/pricing
CLAUDE_4_PRICES = {
    "Claude 4.6 Sonnet": (3, 15),
    "Claude 4.5 Sonnet": (3, 15),
    "Claude 4.0 Sonnet": (3, 15),
    "Claude 4.5 Haiku": (1, 5),
    "Claude 4.6 Opus": (5, 25),
    "Claude 4.5 Opus": (5, 25),
    "Claude 4.1 Opus": (15, 75),
    "Claude 4.0 Opus": (15, 75),
}


@pytest.mark.parametrize("model_name, prices", CLAUDE_4_PRICES.items())
def test_claude4_usage_is_priced_for_resolved_profile_id(model_name, prices):
    # The Converse handlers pass the resolved profile ID, not "anthropic claude",
    # so the family-level price is never matched and each model needs its own.
    instance = object.__new__(Model)
    profile_id = "global." + model_ids.BEDROCK_MODEL_IDS["anthropic claude"][model_name]
    credentials = {"model_parameters": {"model_name": model_name}}
    with (
        patch.object(Model, "predefined_models", return_value=[]),
        patch.object(
            llm_mod.LargeLanguageModel,
            "_calc_response_usage",
            return_value=SimpleNamespace(latency=0.0),
        ),
    ):
        usage = instance._calc_response_usage(profile_id, credentials, 1_000_000, 1_000_000)
    assert (float(usage.prompt_price), float(usage.completion_price)) == prices
    assert float(usage.total_price) == sum(prices)


@pytest.mark.parametrize(
    "model_name",
    [
        name
        for family in ("anthropic claude", "anthropic claude 5")
        for name in model_ids.BEDROCK_MODEL_IDS[family]
    ],
)
def test_every_selectable_claude_model_has_its_own_price(model_name):
    pricing = Model._get_model_specific_pricing(None, "", model_name, [])
    assert pricing, f"{model_name} would be recorded with a total_price of 0"
