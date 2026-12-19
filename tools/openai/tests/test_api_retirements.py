from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from dify_plugin.entities.tool import ToolRuntime
from openai import OpenAI
from tools.dalle2 import DallE2Tool
from tools.dalle3 import DallE3Tool
from tools.deep_research import DeepResearchTool


@pytest.mark.parametrize(
    ("endpoint", "expected_model", "expected_search"),
    [
        ("https://api.openai.com/v1", "gpt-5.6-sol", "web_search"),
        ("https://api.example.com/v1", "o4-mini-deep-research", "web_search_preview"),
    ],
)
def test_research_start_with_saved_model(endpoint, expected_model, expected_search):
    response = SimpleNamespace(id="response-1")
    create = MagicMock(return_value=response)
    client = SimpleNamespace(
        base_url=OpenAI(api_key="test", base_url=endpoint).base_url,
        responses=SimpleNamespace(create=create),
    )
    tool = DeepResearchTool(runtime=None, session=None)

    list(
        tool._handle_start(
            client,
            {
                "model": "o4-mini-deep-research",
                "prompt": "Research query",
                "temperature": 0.5,
            },
        )
    )

    args = create.call_args.kwargs
    assert args["model"] == expected_model
    assert args["background"] is True
    assert args["tools"][0]["type"] == expected_search
    assert ("temperature" in args) == (expected_search == "web_search_preview")


@pytest.mark.parametrize(
    ("tool_class", "module", "model"),
    [
        (DallE2Tool, "tools.dalle2", "dall-e-2"),
        (DallE3Tool, "tools.dalle3", "dall-e-3"),
    ],
)
def test_dalle_remains_available_with_compatible_endpoint(
    tool_class, module, model, monkeypatch
):
    runtime = ToolRuntime(
        user_id="test", session_id=None, credentials={"openai_api_key": "test"}
    )
    tool = tool_class(runtime=runtime, session=None)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)

    with pytest.raises(ValueError, match="OpenAI retired DALL-E"):
        list(tool._invoke({"prompt": "test"}))

    generate = MagicMock(return_value=SimpleNamespace(data=[]))
    client = SimpleNamespace(
        base_url=OpenAI(api_key="test", base_url="https://api.example.com").base_url,
        images=SimpleNamespace(generate=generate),
    )
    monkeypatch.setattr(f"{module}.OpenAI", lambda **kwargs: client)
    list(tool._invoke({"prompt": "test"}))
    assert generate.call_args.kwargs["model"] == model


@pytest.mark.parametrize(
    ("base_url", "env_url", "model", "expected"),
    [
        (None, None, None, "gpt-image-2.6-flare"),
        ("https://api.openai.com/v1", "https://gateway.example/v1", "auto", "gpt-image-2.6-flare"),
        ("https://gateway.example/v1", None, "auto", "gpt-image-2"),
        (None, "https://gateway.example/v1", None, "gpt-image-2"),
        (None, None, "gpt-image-2", "gpt-image-2"),
        ("https://gateway.example/v1", None, "gpt-image-2.6-sunburst", "gpt-image-2.6-sunburst"),
    ],
)
def test_numbered_gpt_image_tools_resolve_default(base_url, env_url, model, expected, monkeypatch):
    from tools.gpt_image_2_edit import GPTImage2EditTool
    from tools.gpt_image_2_generate import GPTImage2GenerateTool

    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    if env_url:
        monkeypatch.setenv("OPENAI_BASE_URL", env_url)
    credentials = {"openai_api_key": "test"}
    if base_url:
        credentials["openai_base_url"] = base_url
    runtime = ToolRuntime(user_id="test", session_id=None, credentials=credentials)
    generate = MagicMock(return_value=SimpleNamespace(data=[], model_dump=lambda **_: {}))
    edit = MagicMock(return_value=SimpleNamespace(data=[], model_dump=lambda **_: {}))
    client = SimpleNamespace(images=SimpleNamespace(generate=generate, edit=edit))
    monkeypatch.setattr("tools.gpt_image_2_generate.OpenAI", lambda **_: client)
    monkeypatch.setattr("tools.gpt_image_2_edit.OpenAI", lambda **_: client)

    class Image:
        blob = b"test-image"
        filename = "input.png"

    monkeypatch.setattr("tools.gpt_image_2_edit.File", Image)
    parameters = {"prompt": "Test", "size": "1536x1024", "quality": "medium"}
    if model is not None:
        parameters["model"] = model
    list(GPTImage2GenerateTool(runtime=runtime, session=None)._invoke(parameters))
    list(GPTImage2EditTool(runtime=runtime, session=None)._invoke({**parameters, "image": Image()}))
    for call in (generate, edit):
        call.assert_called_once()
        assert call.call_args.kwargs["model"] == expected
        assert call.call_args.kwargs["size"] == "1536x1024"
        assert call.call_args.kwargs["quality"] == "medium"


def test_numbered_gpt_image_tools_offer_the_automatic_model():
    from pathlib import Path

    import yaml

    for filename in ("gpt_image_2_generate.yaml", "gpt_image_2_edit.yaml"):
        path = Path(__file__).resolve().parent.parent / "tools" / filename
        config = yaml.safe_load(path.read_text())
        model = next(param for param in config["parameters"] if param["name"] == "model")
        assert model["default"] == "auto"
        assert {"auto", "gpt-image-2", "gpt-image-2.6-flare"} <= {
            option["value"] for option in model["options"]
        }
