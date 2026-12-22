import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
import yaml
from dify_plugin.entities.model import AIModelEntity
from dify_plugin.entities.model.message import UserPromptMessage
from google.genai import types
from google.oauth2.credentials import Credentials
from models.llm import llm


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
