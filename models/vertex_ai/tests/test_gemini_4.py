"""Wave B: Gemini 4 + Nano Banana catalog and request-config behavior."""

import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
import yaml
from dify_plugin.entities.model import AIModelEntity
from dify_plugin.entities.model.message import (
    TextPromptMessageContent,
    UserPromptMessage,
    VideoPromptMessageContent,
)
from dify_plugin.errors.model import InvokeBadRequestError
from google.genai import types
from google.oauth2.credentials import Credentials

from models.llm import llm

LLM_DIR = Path(__file__).parents[1] / "models/llm"
CREDS = {"vertex_project_id": "test-project", "vertex_location": "europe-west4"}
US_CREDS = {"vertex_project_id": "test-project", "vertex_location": "us"}


def _load(name):
    return yaml.safe_load((LLM_DIR / f"{name}.yaml").read_text())


@pytest.mark.parametrize(
    "model,price_in,price_out,thinking_default,thinking_options",
    [
        ("gemini-4-carbon", "4.00", "20.00", "Medium", ["Low", "Medium", "High"]),
        ("gemini-4-neon", "3.00", "15.00", "High", ["Low", "Medium", "High", "Xhigh"]),
        ("gemini-4-hydrogen", "1.50", "7.50", "High", ["Low", "Medium", "High", "Xhigh"]),
        ("gemini-helium", "1.50", "7.50", "High", ["Minimal", "Low", "Medium", "High", "Xhigh"]),
    ],
)
def test_gemini_4_schema(model, price_in, price_out, thinking_default, thinking_options):
    schema = _load(model)
    assert schema["model"] == model
    assert schema["model_properties"]["context_size"] == 1048576
    assert schema["pricing"]["input"] == price_in
    assert schema["pricing"]["output"] == price_out
    rules = {r["name"]: r for r in schema["parameter_rules"]}
    assert rules["thinking_level"]["default"] == thinking_default
    assert rules["thinking_level"]["options"] == thinking_options
    assert rules["max_output_tokens"]["max"] == 1048576
    # Sampling and service-tier params are not offered: Gemini 4 ignores or
    # rejects them, and the plugin does not implement tier pricing.
    assert not {"temperature", "top_p", "top_k", "thinking_budget", "service_tier"} & rules.keys()
    # Gemini 4 models are not global-only by default: _gemini_location honors
    # the configured us/eu multi-region endpoints and falls back to global
    # for any other location (covered by test_gemini_4_generate_content).


def _capture_config(monkeypatch, model, params, creds=None):
    client = SimpleNamespace(
        models=SimpleNamespace(
            generate_content=Mock(return_value="response"),
            generate_content_stream=Mock(return_value=iter(())),
        )
    )
    create = Mock(return_value=client)
    monkeypatch.setattr(llm.genai, "Client", create)
    instance = llm.VertexAiLargeLanguageModel([])
    monkeypatch.setattr(instance, "_handle_generate_response", lambda *a: "handled")
    instance._generate(model, creds or CREDS, [UserPromptMessage(content="Hi")], params, stream=False)
    return create, client.models.generate_content.call_args.kwargs["config"]


def test_gemini_4_carbon_config_strips_sampling_and_budget(monkeypatch):
    create, config = _capture_config(
        monkeypatch,
        "gemini-4-carbon",
        {
            "temperature": 0.7,
            "top_p": 0.9,
            "top_k": 40,
            "thinking_budget": 1024,
            "thinking_level": "High",
            "include_thoughts": True,
            "max_output_tokens": 65536,
        },
    )
    assert create.call_args.kwargs["location"] == "global"
    assert config.temperature is None
    assert config.top_p is None
    assert config.top_k is None
    assert config.thinking_config.thinking_level == types.ThinkingLevel.HIGH
    assert config.thinking_config.thinking_budget is None


def test_gemini_4_neon_xhigh_goes_on_the_wire(monkeypatch):
    _, config = _capture_config(
        monkeypatch,
        "gemini-4-neon",
        {"thinking_level": "Xhigh", "include_thoughts": True, "max_output_tokens": 65536},
    )
    # SDK 2.33 has no XHIGH enum member: the level must travel via extra_body
    # and must NOT be silently dropped.
    assert config.thinking_config.thinking_level is None
    assert config.thinking_config.include_thoughts is True
    extra_body = config.http_options.extra_body
    assert extra_body["generationConfig"]["thinkingConfig"]["thinkingLevel"] == "XHIGH"


def test_helium_xhigh_on_wire_sampling_stripped_and_routing(monkeypatch):
    # Helium (gemini-helium) is Gemini 4-family despite no "4" prefix:
    # sampling + thinking_budget must be stripped, Xhigh goes via
    # extra_body. Unsupported locations fail closed (covered by
    # test_helium_location_fail_closed).
    create, config = _capture_config(
        monkeypatch,
        "gemini-helium",
        {
            "temperature": 0.7,
            "thinking_budget": 1024,
            "thinking_level": "Xhigh",
            "include_thoughts": True,
            "max_output_tokens": 65536,
        },
        creds=US_CREDS,
    )
    assert create.call_args.kwargs["location"] == "us"
    assert config.temperature is None
    assert config.thinking_config.thinking_budget is None
    assert config.thinking_config.thinking_level is None
    extra_body = config.http_options.extra_body
    assert extra_body["generationConfig"]["thinkingConfig"]["thinkingLevel"] == "XHIGH"


def test_helium_location_fail_closed():
    # Helium has no eu/regional endpoint: an unsupported location must
    # fail closed with an explicit error instead of silently routing to
    # global (which provides no data-residency guarantee). Listing the
    # model under Global-only Models is the explicit global opt-in.
    instance = llm.VertexAiLargeLanguageModel([])
    loc = instance._gemini_location
    assert loc("gemini-helium", {"vertex_location": "us"}) == "us"
    assert loc("gemini-helium", {"vertex_location": "global"}) == "global"
    for unsupported in ("eu", "europe-west4"):
        with pytest.raises(InvokeBadRequestError, match="not served in location"):
            loc("gemini-helium", {"vertex_location": unsupported})
    opted_in = {"vertex_location": "eu", "vertex_global_models": "gemini-helium"}
    assert loc("gemini-helium", opted_in) == "global"
    # Hydrogen keeps honoring eu (contrast case).
    assert loc("gemini-4-hydrogen", {"vertex_location": "eu"}) == "eu"
    assert "gemini-helium" in llm.NO_SAMPLING_MODELS
    assert "gemini-helium" in llm.GEMINI_4_MODELS


def test_helium_minimal_thinking_level_maps_to_enum(monkeypatch):
    # The declared SDK floor (>=2.34.0) guarantees the MINIMAL enum member.
    _, config = _capture_config(
        monkeypatch,
        "gemini-helium",
        {"thinking_level": "Minimal", "include_thoughts": True, "max_output_tokens": 65536},
        creds=US_CREDS,
    )
    assert config.thinking_config.thinking_level == types.ThinkingLevel.MINIMAL


def test_helium_generate_content_routing_and_pricing(monkeypatch):
    # End-to-end (mock transport): global location, Minimal reaches the
    # wire, sampling/budget are stripped, and global pricing ($1.50/$7.50)
    # applies with the 95% cached-content discount. (Unsupported-location
    # fail-closed behavior is covered by test_helium_location_fail_closed.)
    name = "gemini-helium"
    path = Path(__file__).parents[1] / f"models/llm/{name}.yaml"
    schema = AIModelEntity(**yaml.safe_load(path.read_text()))
    model = llm.VertexAiLargeLanguageModel([schema])

    def respond(request):
        assert f"/locations/global/publishers/google/models/{name}:" in request.url.path
        body = json.loads(request.content)
        config = body["generationConfig"]
        thinking = config["thinkingConfig"]
        assert thinking.get("thinkingLevel", thinking.get("thinking_level")) == "MINIMAL"
        assert "temperature" not in config
        assert "thinkingBudget" not in thinking and "thinking_budget" not in thinking
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {"role": "model", "parts": [{"text": "Hi"}]},
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 100,
                    "cachedContentTokenCount": 20,
                    "candidatesTokenCount": 8,
                    "thoughtsTokenCount": 2,
                },
            },
        )

    create = llm.genai.Client

    def client(**kwargs):
        return create(
            **kwargs,
            credentials=Credentials(token="test"),
            http_options=types.HttpOptions(client_args={"transport": httpx.MockTransport(respond)}),
        )

    monkeypatch.setattr(llm.genai, "Client", client)
    result = model._generate(
        name,
        {"vertex_project_id": "test-project", "vertex_location": "global"},
        [UserPromptMessage(content="Hello")],
        {
            "thinking_level": "Minimal",
            "include_thoughts": True,
            "max_output_tokens": 131072,
            "temperature": 0.8,
            "thinking_budget": 200,
        },
        stream=False,
    )
    assert result.message.content == "Hi"
    assert result.usage.prompt_price == Decimal("1.50") * 81 / 1_000_000
    assert result.usage.completion_price == Decimal("7.50") * 10 / 1_000_000


def test_helium_video_part_sent_without_media_processing(monkeypatch):
    # Video parts go out as inline data with NO explicit media_processing:
    # on the Vertex path the locked SDK has no AUTO option, so processing
    # is static (documented in the README/YAML). This pins that contract.
    name = "gemini-helium"
    path = Path(__file__).parents[1] / f"models/llm/{name}.yaml"
    schema = AIModelEntity(**yaml.safe_load(path.read_text()))
    model = llm.VertexAiLargeLanguageModel([schema])

    def respond(request):
        assert f"/locations/global/publishers/google/models/{name}:" in request.url.path
        body = json.loads(request.content)
        parts = body["contents"][0]["parts"]
        assert "video/mp4" in json.dumps(parts)
        # media_processing lives on the video Part, not the generation
        # config: the serialized part must not carry it in either casing.
        video_part = next(p for p in parts if "video/mp4" in json.dumps(p))
        assert "mediaProcessing" not in video_part
        assert "media_processing" not in video_part
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {"role": "model", "parts": [{"text": "Hi"}]},
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 10,
                    "candidatesTokenCount": 2,
                    "thoughtsTokenCount": 0,
                },
            },
        )

    create = llm.genai.Client

    def client(**kwargs):
        return create(
            **kwargs,
            credentials=Credentials(token="test"),
            http_options=types.HttpOptions(client_args={"transport": httpx.MockTransport(respond)}),
        )

    monkeypatch.setattr(llm.genai, "Client", client)
    result = model._generate(
        name,
        {"vertex_project_id": "test-project", "vertex_location": "global"},
        [
            UserPromptMessage(
                content=[
                    VideoPromptMessageContent(
                        format="mp4", mime_type="video/mp4", base64_data="AAAA"
                    ),
                    TextPromptMessageContent(data="Describe this video"),
                ]
            )
        ],
        {"thinking_level": "Minimal", "include_thoughts": True, "max_output_tokens": 1024},
        stream=False,
    )
    assert result.message.content == "Hi"


def test_nano_banana_21_keeps_thinking_and_strips_sampling(monkeypatch):
    _, config = _capture_config(
        monkeypatch,
        "gemini-nano-banana-2.1",
        {
            "temperature": 0.7,
            "thinking_level": "Medium",
            "include_thoughts": False,
            "aspect_ratio": "16:9",
            "resolution": "2K",
            "max_output_tokens": 32768,
        },
    )
    assert config.temperature is None
    assert config.thinking_config.thinking_level == types.ThinkingLevel.MEDIUM
    assert config.response_modalities == ["TEXT", "IMAGE"]
    assert config.image_config.aspect_ratio == "16:9"
    assert config.image_config.image_size == "2K"


def test_gemini_3_pro_image_preserves_include_thoughts_only(monkeypatch):
    # Pro Image always thinks at HIGH (level cannot be set), but
    # include_thoughts=false omits intermediate thought parts — it must survive.
    _, config = _capture_config(
        monkeypatch,
        "gemini-3-pro-image",
        {"include_thoughts": False, "thinking_level": "High", "max_output_tokens": 32768},
    )
    assert config.thinking_config is not None
    assert config.thinking_config.include_thoughts is False
    assert config.thinking_config.thinking_level is None
    assert config.response_modalities == ["TEXT", "IMAGE"]


def test_flash_image_preserves_include_thoughts(monkeypatch):
    _, config = _capture_config(
        monkeypatch,
        "gemini-3.1-flash-image",
        {"include_thoughts": False, "thinking_level": "High", "max_output_tokens": 32768},
    )
    assert config.thinking_config is not None
    assert config.thinking_config.include_thoughts is False
    assert config.thinking_config.thinking_level is None


def test_lite_image_documented_limits():
    schema = _load("gemini-3.1-flash-lite-image")
    assert schema["model_properties"]["context_size"] == 65536
    rules = {r["name"]: r for r in schema["parameter_rules"]}
    assert rules["max_output_tokens"]["max"] == 4096
    assert rules["max_output_tokens"]["default"] == 4096
    assert rules["resolution"]["options"] == ["1K"]


def test_pro_image_documented_limits():
    schema = _load("gemini-3-pro-image")
    assert schema["model_properties"]["context_size"] == 65536
    rules = {r["name"]: r for r in schema["parameter_rules"]}
    assert rules["max_output_tokens"]["max"] == 32768
    assert "include_thoughts" in rules
    assert "thinking_level" not in rules
    assert "gemini-3-pro-image" in llm.IMAGE_MODELS_WITHOUT_THINKING_CONFIG


@pytest.mark.parametrize(
    "model",
    ["gemini-nano-banana-3", "gemini-nano-banana-2.1", "gemini-3-pro-image", "gemini-3.1-flash-lite-image"],
)
def test_nano_banana_models_registered(model):
    assert model in llm.IMAGE_GENERATION_MODELS
    assert model in llm.GLOBAL_ONLY_MODELS_DEFAULT
    schema = _load(model)
    assert schema["model"] == model
    assert "structured-output" not in schema["features"]


def test_nano_banana_3_sampling_stripped_and_no_thinking_rules():
    schema = _load("gemini-nano-banana-3")
    rules = {r["name"]: r for r in schema["parameter_rules"]}
    assert "thinking_level" not in rules
    assert "include_thoughts" not in rules
    assert "gemini-nano-banana-3" in llm.NO_SAMPLING_MODELS
    assert "gemini-nano-banana-3" in llm.IMAGE_MODELS_WITHOUT_THINKING_CONFIG


# End-to-end generate test retained from upstream (#4477): wire-level thinking
# level, sampling stripping, automatic continuation, and Gemini 4 pricing
# (regional uplift + cached-content discount) across the model family.
@pytest.mark.parametrize(
    "family,level,location,expected_location,price_in,price_out",
    [
        ("argon", "Medium", "us-central1", "global", "4", "20"),
        ("carbon", "Low", "global", "global", "4", "20"),
        ("neon", "Xhigh", "us", "us", "3.30", "16.50"),
        ("hydrogen", "Xhigh", "eu", "eu", "1.65", "8.25"),
    ],
)
@pytest.mark.parametrize("stream", [False, True])
def test_gemini_4_generate_content(
    monkeypatch, family, level, location, expected_location, price_in, price_out, stream
):
    name = f"gemini-4-{family}"
    path = Path(__file__).parents[1] / f"models/llm/{name}.yaml"
    schema = AIModelEntity(**yaml.safe_load(path.read_text()))
    assert level in next(r.options for r in schema.parameter_rules if r.name == "thinking_level")
    model = llm.VertexAiLargeLanguageModel([schema])
    calls = []

    def respond(request):
        assert (
            f"/locations/{expected_location}/publishers/google/models/{name}:" in request.url.path
        )
        body = json.loads(request.content)
        config = body["generationConfig"]
        thinking = config["thinkingConfig"]
        assert thinking.get("thinkingLevel", thinking.get("thinking_level")) == level.upper()
        assert thinking.get("includeThoughts", thinking.get("include_thoughts")) is True
        assert config["maxOutputTokens"] == 131072
        assert "temperature" not in config
        payload = {
            "candidates": [
                {"content": {"role": "model", "parts": [{"text": "Hi"}]}, "finishReason": "STOP"}
            ],
            "usageMetadata": {
                "promptTokenCount": 100,
                "cachedContentTokenCount": 20,
                "candidatesTokenCount": 8,
                "thoughtsTokenCount": 2,
            },
        }
        candidate = payload["candidates"][0]
        if not calls:
            candidate.update(finishReason="CONTINUATION", continuationToken="bmV4dA==")
        else:
            assert len(calls) == 1
            assert body["continuationToken"] == "bmV4dA=="
            candidate["content"]["parts"][0]["text"] = " there"
        calls.append(request)
        if stream:
            events = []
            if len(calls) == 2:
                events.append({"candidates": [{"content": candidate.pop("content")}]})
            events.append(payload)
            return httpx.Response(
                200,
                text="".join(f"data: {json.dumps(event)}\n\n" for event in events),
                headers={"Content-Type": "text/event-stream"},
            )
        return httpx.Response(200, json=payload)

    create = llm.genai.Client

    def client(**kwargs):
        return create(
            **kwargs,
            credentials=Credentials(token="test"),
            http_options=types.HttpOptions(client_args={"transport": httpx.MockTransport(respond)}),
        )

    monkeypatch.setattr(llm.genai, "Client", client)
    params = {
        "thinking_level": level,
        "include_thoughts": True,
        "max_output_tokens": 131072,
        "temperature": 0.8,
        "thinking_budget": 200,
    }
    result = model._generate(
        name,
        {"vertex_project_id": "test-project", "vertex_location": location},
        [UserPromptMessage(content="Hello")],
        params,
        stream=stream,
    )
    if stream:
        chunks = list(result)
        assert "".join(chunk.delta.message.content for chunk in chunks) == "Hi there"
        [usage] = [chunk.delta.usage for chunk in chunks if chunk.delta.usage]
    else:
        assert result.message.content == "Hi there"
        usage = result.usage
    assert len(calls) == 2
    assert usage.prompt_tokens == 200
    assert usage.completion_tokens == 20
    assert usage.prompt_price == Decimal(price_in) * 162 / 1_000_000
    assert usage.completion_price == Decimal(price_out) * 20 / 1_000_000
    assert usage.total_price == usage.prompt_price + usage.completion_price
