from pathlib import Path

import pytest
import yaml
from dify_plugin.entities.model import AIModelEntity, ParameterType
from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    ImagePromptMessageContent,
    PromptMessageTool,
    TextPromptMessageContent,
)
from openai.types.responses.response_output_item import ImageGenerationCall

from models.llm import decisions, responses
from models.llm.llm import OpenAILargeLanguageModel

MODEL = "gpt-5.6"
SETTINGS = {"enable_web_search", "enable_image_generation"}


def _llm(model=MODEL):
    path = Path(__file__).resolve().parents[1] / "models" / "llm" / f"{model}.yaml"
    return OpenAILargeLanguageModel(
        [AIModelEntity.model_validate(yaml.safe_load(path.read_bytes()))]
    )


@pytest.fixture(params=[False, True], ids=["blocking", "stream"])
def invoke_native(request, prompt_messages, mocker):
    """Exercise the public SDK, including parameter filtering and chunking."""
    stream = request.param
    create = mocker.patch("models.llm.llm.OpenAI").return_value.responses.create

    def invoke(response, settings, *, events=(), tools=None, stop=None):
        create.return_value = (
            [*events, {"type": "response.completed", "response": response}]
            if stream
            else response
        )
        chunks = list(
            _llm().invoke(
                model=MODEL,
                credentials={"openai_api_key": "test"},
                prompt_messages=prompt_messages,
                model_parameters=settings,
                tools=tools,
                stop=stop,
                stream=stream,
            )
        )
        params = create.call_args.kwargs
        assert params.get("stream", False) is stream
        assert SETTINGS.isdisjoint(params)
        return chunks, params

    return invoke


def test_native_tools_follow_protocol_without_mutating_cached_schema():
    llm = _llm()

    def rules(protocol):
        params = llm.get_parameter_rules(MODEL, {"api_protocol": protocol})
        return [rule for rule in params if rule.name in SETTINGS]

    enabled = rules("responses")
    assert [rule.label.en_us for rule in enabled] == [
        "Enable Web Search",
        "Enable Image Generation",
    ]
    assert all(
        rule.type == ParameterType.BOOLEAN and rule.default is False for rule in enabled
    )
    assert not rules("chat")
    assert rules("responses") == enabled


@pytest.mark.parametrize("model", ["gpt-audio-1.5", "gpt-5", decisions.MODEL])
def test_native_tools_hidden_on_unsupported_models(model):
    assert not SETTINGS.intersection(
        rule.name for rule in _llm(model).get_parameter_rules(model, {})
    )


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        ({}, []),
        ({"enable_web_search": False, "enable_image_generation": False}, []),
        ({"enable_web_search": True}, ["web_search"]),
        ({"enable_image_generation": True}, ["image_generation"]),
        (
            {"enable_web_search": True, "enable_image_generation": True},
            ["web_search", "image_generation"],
        ),
    ],
)
def test_native_tools_coexist_with_functions(
    settings, expected, invoke_native, response_factory
):
    tool = PromptMessageTool(name="lookup", description="Look up", parameters={})
    chunks, request = invoke_native(
        response_factory(output_text="Answer"), settings, tools=[tool]
    )
    assert [tool["type"] for tool in request["tools"]] == ["function", *expected]
    assert request["tools"][0]["name"] == "lookup"
    assert "".join(chunk.delta.message.content for chunk in chunks) == "Answer"


@pytest.mark.parametrize("text", ["", "Caption"])
def test_completed_images_are_returned_once(text, invoke_native, response_factory):
    first = ImageGenerationCall(
        type="image_generation_call", id="i1", result="YWJj", status="completed"
    )
    second = ImageGenerationCall(
        type="image_generation_call",
        id="i2",
        result="ZGVm",
        status="completed",
        output_format="jpeg",
    )
    output = [
        first,
        second,
        {"type": "image_generation_call", "status": "failed", "result": "ignored"},
    ]
    if text:
        output.insert(0, {"type": "message", "content": text})
        output.insert(2, {"type": "message", "content": "!"})
        output.append(
            {
                "type": "function_call",
                "call_id": "call",
                "name": "lookup",
                "arguments": "{}",
            }
        )
    events = [
        {"type": "response.output_text.delta", "delta": text},
        {
            "type": "response.image_generation_call.partial_image",
            "partial_image_b64": "partial",
        },
        {"type": "response.output_item.done", "item": first},
        {"type": "response.output_text.delta", "delta": "!" if text else ""},
    ]
    chunks, request = invoke_native(
        response_factory(output=output),
        {"enable_image_generation": True},
        events=events,
    )
    assert request["tools"] == [{"type": "image_generation"}]
    messages = [chunk.delta.message for chunk in chunks]
    parts = []
    for message in messages:
        if isinstance(message.content, list):
            parts.extend(message.content)
        elif message.content:
            parts.append(TextPromptMessageContent(data=message.content))

    assert [part.type.value for part in parts] == (
        ["text", "image", "text", "image"] if text else ["image", "image"]
    )
    images = [p for p in parts if isinstance(p, ImagePromptMessageContent)]
    assert [(i.base64_data, i.format, i.mime_type) for i in images] == [
        ("YWJj", "png", "image/png"),
        ("ZGVm", "jpeg", "image/jpeg"),
    ]
    # Images travel once, in separate frames, and are restored for the next turn.
    frames = [chunk.model_dump_json() for chunk in chunks]
    assert sum("YWJj" in frame or "ZGVm" in frame for frame in frames) == 2
    message = AssistantPromptMessage(
        content=parts, opaque_body=messages[-1].opaque_body
    )
    assert message.get_text_content() == (text + "!" if text else "")
    replay = responses.input_items([message])
    assert [i["result"] for i in replay if i["type"] == "image_generation_call"] == [
        "YWJj",
        "ZGVm",
        None,
    ]
    if text:
        assert [call.id for call in messages[-1].tool_calls] == ["call"]
        assert replay[-1]["call_id"] == "call"
    usage = chunks[-1].delta.usage
    assert (usage.prompt_tokens, usage.completion_tokens) == (11, 7)


def test_search_between_reasoning_items_preserves_image_caption(
    invoke_stream, response_factory
):
    output, events = [], []
    for summary in ("Search", "Draw"):
        reasoning = {"type": "reasoning", "summary": [{"text": summary}]}
        output.append(reasoning)
        events.extend(
            [
                {"type": "response.reasoning_summary_text.delta", "delta": summary},
                {"type": "response.output_item.done", "item": reasoning},
            ]
        )
    output.insert(1, {"type": "web_search_call", "status": "completed"})
    image = {"type": "image_generation_call", "status": "completed", "result": "YWJj"}
    output.extend([image, {"type": "message", "content": "Caption"}])
    events.extend(
        [
            {"type": "response.output_item.done", "item": image},
            {"type": "response.output_text.delta", "delta": "Caption"},
            {"type": "response.completed", "response": response_factory(output=output)},
        ]
    )

    chunks, _, _ = invoke_stream(events)
    assert "".join(chunk.delta.message.get_text_content() for chunk in chunks) == (
        "<think>\nSearch\n</think>\n<think>\nDraw\n</think>\nCaption"
    )


@pytest.mark.parametrize(
    ("tail", "expected"),
    [
        (
            [
                {"type": "message", "content": "Caption ST"},
                {"type": "message", "content": "OP hidden"},
            ],
            "Caption ",
        ),
        (
            [{"type": "reasoning", "summary": [{"text": "Plan STOP hidden"}]}],
            "<think>\nPlan \n</think>\n",
        ),
    ],
)
def test_stop_preserves_earlier_images(tail, expected, invoke_native, response_factory):
    image = {"type": "image_generation_call", "status": "completed", "result": "YWJj"}
    response = response_factory(output=[image, *tail, {**image, "result": "ZGVm"}])
    chunks, _ = invoke_native(
        response, {"enable_image_generation": True}, stop=["STOP"]
    )
    assert chunks[0].delta.message.content[0].base64_data == "YWJj"
    assert (
        "".join(chunk.delta.message.get_text_content() for chunk in chunks) == expected
    )
    assert all("ZGVm" not in chunk.model_dump_json() for chunk in chunks)
    assert chunks[-1].delta.message.opaque_body is None
