from datetime import datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from dify_plugin.entities.model import AIModelEntity
from dify_plugin.entities.model.message import UserPromptMessage
from google.genai import types
from models.llm.llm import GoogleLargeLanguageModel


def model_for(name):
    path = Path(__file__).parents[1] / "llm" / f"{name}.yaml"
    schema = AIModelEntity.model_validate(yaml.safe_load(path.read_text()))
    return GoogleLargeLanguageModel(model_schemas=[schema])


@pytest.mark.parametrize(
    ("model", "size", "image_rate", "text_rate"),
    [
        ("gemini-nano-banana-3", "8K", "30", "7.5"),
        ("gemini-nano-banana-2.1", "4K", "30", "7.5"),
        ("gemini-3.1-flash-image", "2K", "60", "3"),
        ("gemini-3.1-flash-lite-image", None, "30", "1.5"),
        ("gemini-3-pro-image", "4K", "120", "12"),
    ],
)
def test_generate_content_uses_image_config_and_prices_modalities(
    model, size, image_rate, text_rate
):
    llm = model_for(model)
    with patch("models.llm.llm.genai.Client") as client, llm.timing_context():
        generate = client.return_value.models.generate_content
        generate.return_value = types.GenerateContentResponse(
            candidates=[
                types.Candidate(content=types.Content(parts=[types.Part(text="ok")]))
            ],
            usage_metadata=types.GenerateContentResponseUsageMetadata(
                prompt_token_count=12,
                candidates_token_count=105,
                candidates_tokens_details=[
                    types.ModalityTokenCount(
                        modality=types.MediaModality.IMAGE, token_count=100
                    ),
                    types.ModalityTokenCount(
                        modality=types.MediaModality.TEXT, token_count=5
                    ),
                ],
                thoughts_token_count=2,
                total_token_count=119,
            ),
        )
        result = llm._generate(
            model,
            {"google_api_key": "test"},
            [UserPromptMessage(content="Draw a tree")],
            {"resolution": size, "aspect_ratio": "3:2", "max_output_tokens": 20},
            stream=False,
        )
    assert generate.call_args.kwargs["model"] == model
    config = generate.call_args.kwargs["config"]
    assert config.image_config.image_size == size
    assert config.image_config.aspect_ratio == "3:2"
    assert config.max_output_tokens is None
    assert set(config.response_modalities) == {"TEXT", "IMAGE"}
    assert (
        result.usage.completion_price
        == (100 * Decimal(image_rate) + 7 * Decimal(text_rate)) / 1_000_000
    )


@pytest.mark.parametrize(
    "name", ["gemini-3.8-flash", "gemini-2.5-pro", "gemini-3.5-flash"]
)
def test_flash_introductory_rate_expires_on_january_first(name):
    model = model_for(name)
    with patch("models.llm.llm.datetime") as clock:
        clock.now.return_value = datetime(2026, 12, 31, 23, 59)
        promo = model.predefined_models()[0].pricing
        clock.now.return_value = datetime(2027, 1, 1)
        regular = model.predefined_models()[0].pricing
    assert (promo.input, promo.output) == (Decimal("0.75"), Decimal("3.75"))
    assert (regular.input, regular.output) == (Decimal("1.50"), Decimal("7.50"))
