import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock

import anthropic
import httpx
import httpx2
import pytest
import yaml
from anthropic.types import (
    ContentBlockDeltaEvent,
    ContentBlockStartEvent,
    ContentBlockStopEvent,
    Message,
    MessageDeltaEvent,
    MessageStartEvent,
    MessageStopEvent,
)
from dify_plugin.core.runtime import Session
from dify_plugin.core.server.stdio.request_reader import StdioRequestReader
from dify_plugin.core.server.stdio.response_writer import StdioResponseWriter
from dify_plugin.entities.model import AIModelEntity, ModelFeature
from dify_plugin.entities.model.llm import LLMResultChunk, LLMResultChunkDelta
from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    UserPromptMessage,
    ensure_prompt_message,
)
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin.errors.model import InvokeError
from dify_plugin.file.file import File, FileType
from dify_plugin.interfaces.agent import AgentModelConfig, ToolEntity
from models.llm import llm as llm_module
from models.llm.llm import AnthropicLargeLanguageModel


def _stream(response, *, tool_arguments=None):
    yield MessageStartEvent(
        type="message_start", message=response.model_copy(update={"content": [], "stop_reason": None})
    )
    for index, block in enumerate(response.content):
        start = block.model_dump(mode="json", exclude_none=True)
        deltas = []
        if block.type == "thinking":
            start.update(thinking="", signature="")
            deltas = [
                {"type": "thinking_delta", "thinking": block.thinking},
                {"type": "signature_delta", "signature": block.signature},
            ]
        elif block.type == "text":
            start["text"] = ""
            deltas = [{"type": "text_delta", "text": block.text}]
        elif block.type == "tool_use":
            start["input"] = {}
            arguments = json.dumps(block.input) if tool_arguments is None else tool_arguments
            deltas = [
                {"type": "input_json_delta", "partial_json": arguments[:5]},
                {"type": "input_json_delta", "partial_json": arguments[5:]},
            ] if arguments else []
        yield ContentBlockStartEvent(
            type="content_block_start", index=index, content_block=start
        )
        for delta in deltas:
            yield ContentBlockDeltaEvent(
                type="content_block_delta", index=index, delta=delta
            )
        yield ContentBlockStopEvent(type="content_block_stop", index=index)
    yield MessageDeltaEvent(
        type="message_delta",
        delta={
            "stop_reason": response.stop_reason,
            "stop_sequence": None,
        },
        usage={"output_tokens": 10},
    )
    yield MessageStopEvent(type="message_stop")


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("with_image", [False, True])
def test_agent_replays_each_assistants_original_signed_content(
    stream, with_image, monkeypatch
):
    for parent in Path(__file__).resolve().parents:
        agent_root = parent / "agent-strategies/cot_agent"
        if agent_root.is_dir():
            monkeypatch.syspath_prepend(str(agent_root))
            break
    else:
        pytest.skip("Agent replay integration requires the cot_agent source tree")
    from strategies.function_calling import FunctionCallingAgentStrategy

    schema = yaml.safe_load(
        (Path(__file__).parents[1] / "models/llm/claude-fable-5-1.yaml").read_text()
    )
    entity = AIModelEntity.model_validate(schema)
    if not stream:
        entity.features.remove(ModelFeature.STREAM_TOOL_CALL)
    responses = []
    expected = []
    for turn in range(2):
        response = Message(
            id=f"msg_{turn}",
            type="message",
            role="assistant",
            model="claude-fable-5-1",
            stop_reason="tool_use",
            usage={"input_tokens": 20, "output_tokens": 10},
            content=[
                {"type": "thinking", "thinking": "", "signature": f"omitted_{turn}"},
                {"type": "text", "text": f"Checking {turn}"},
                {
                    "type": "tool_use",
                    "id": f"tool_{turn}_a",
                    "name": "lookup",
                    "input": {"q": "a"},
                },
                {"type": "redacted_thinking", "data": f"encrypted_{turn}"},
                {
                    "type": "thinking",
                    "thinking": "Next check",
                    "signature": f"progress_{turn}",
                },
                {
                    "type": "tool_use",
                    "id": f"tool_{turn}_b",
                    "name": "lookup",
                    "input": {"q": "b"},
                },
            ],
        )
        responses.append(response)
        expected.append(
            [
                block.model_dump(mode="json", exclude_none=True)
                for block in response.content
            ]
        )

    responses.append(
        Message(
            id="done",
            type="message",
            role="assistant",
            model="claude-fable-5-1",
            stop_reason="end_turn",
            usage={"input_tokens": 20, "output_tokens": 10},
            content=[{"type": "text", "text": "Done"}],
        )
    )
    histories = []
    requests = []
    tool_definitions = []

    def respond(request):
        invocation = json.loads(request.content)["data"]["data"]
        payload = invocation["request"]
        assert payload["stream"] is stream
        history = [
            ensure_prompt_message(message) for message in payload["prompt_messages"]
        ]
        tool_definitions.append(payload["tools"])
        llm = AnthropicLargeLanguageModel(model_schemas=[entity])
        _, messages = llm._convert_prompt_messages(history)
        histories.append(history)
        requests.append(messages)
        response = responses[len(requests) - 1]
        if stream:
            chunks = list(
                llm._handle_chat_generate_stream_response(
                    response.model, {}, _stream(response), history
                )
            )
            # A later chunk without metadata must not erase the signed content.
            chunks.append(
                LLMResultChunk(
                    model=response.model,
                    delta=LLMResultChunkDelta(
                        index=len(chunks),
                        message=AssistantPromptMessage(content=""),
                    ),
                )
            )
        else:
            result = llm._handle_chat_generate_response(
                response.model, {}, response, history
            )
            chunks = [
                LLMResultChunk(
                    model=result.model,
                    delta=LLMResultChunkDelta(
                        index=0,
                        message=result.message,
                        usage=result.usage,
                    ),
                )
            ]
        events = [
            {
                "session_id": "replay",
                "event": "backwards_response",
                "data": {
                    "backwards_request_id": invocation["backwards_request_id"],
                    "event": "response",
                    "message": "",
                    "data": chunk.model_dump(mode="json"),
                },
            }
            for chunk in chunks
        ]
        return httpx.Response(200, text="\n".join(map(json.dumps, events)))

    client_type = httpx.Client
    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(
        "dify_plugin.core.runtime.httpx.Client",
        lambda: client_type(transport=transport),
    )
    tool = ToolEntity.model_validate(
        {
            "identity": {
                "author": "test",
                "name": "lookup",
                "label": {"en_US": "lookup"},
                "provider": "test",
            },
            "provider_type": "mcp",
            "runtime_parameters": {},
            "parameters": [
                {
                    "name": "q",
                    "type": "string",
                    "form": "llm",
                    "label": {"en_US": "Query"},
                    "human_description": {"en_US": "Query to look up"},
                    "llm_description": "Query to look up",
                    "input_schema": {"type": "string", "enum": ["a", "b"]},
                }
            ],
        }
    )

    def invoke_tool(**kwargs):
        tool.parameters[0].llm_description = "Changed after execution"
        tool.parameters[0].input_schema["enum"].append("changed")
        return iter(
            [
                ToolInvokeMessage(
                    type=ToolInvokeMessage.MessageType.TEXT,
                    message=ToolInvokeMessage.TextMessage(text="Found"),
                )
            ]
        )

    image = File(
        url="https://example.invalid/image.png",
        mime_type="image/png",
        filename="image.png",
        extension=".png",
        size=3,
        type=FileType.IMAGE,
    )
    image._blob = b"png"
    model = AgentModelConfig(
        provider="anthropic",
        model="claude-fable-5-1",
        mode="chat",
        entity=entity,
        history_prompt_messages=[
            UserPromptMessage(content="First question"),
            AssistantPromptMessage(content="Earlier ordinary answer"),
        ],
    )
    with ThreadPoolExecutor(max_workers=1) as executor:
        session = Session(
            session_id="replay",
            executor=executor,
            reader=StdioRequestReader(),
            writer=StdioResponseWriter(),
            dify_plugin_daemon_url="http://daemon.test",
        )
        session.tool.invoke = Mock(side_effect=invoke_tool)
        strategy = FunctionCallingAgentStrategy(runtime=Mock(), session=session)
        output = list(
            strategy._invoke(
                {
                    "query": "Second question",
                    "instruction": "Use lookup",
                    "files": [image] if with_image else [],
                    "model": model,
                    "tools": [tool],
                    "maximum_iterations": 3,
                }
            )
        )

    assert len(requests) == 3
    assert session.tool.invoke.call_count == 4
    assert len(model.history_prompt_messages) == 2
    [metadata] = [
        item.message.model_dump_json()
        for item in output
        if item.type == ToolInvokeMessage.MessageType.JSON
    ]
    for private_value in ("model_history", "omitted_0", "encrypted_0", "progress_1", "cG5n"):
        assert private_value not in metadata
    assert ("cG5n" in json.dumps(requests[0])) == with_image
    assert all(definitions == tool_definitions[0] for definitions in tool_definitions)
    for turn, messages in enumerate(requests):
        assert messages[:3] == requests[0][:3]
        assistants = [
            message["content"] for message in messages if message["role"] == "assistant"
        ]
        assert assistants == [
            [{"type": "text", "text": "Earlier ordinary answer"}],
            *expected[:turn],
        ]
    assistants[-1][0]["signature"] = "changed"
    _, messages = AnthropicLargeLanguageModel()._convert_prompt_messages(histories[-1])
    assert [
        message["content"] for message in messages if message["role"] == "assistant"
    ][1:] == expected


def _tool_response(stop_reason="tool_use", **tool_input):
    return Message(
        id="msg_1",
        type="message",
        role="assistant",
        model="claude-fable-5-1",
        stop_reason=stop_reason,
        usage={"input_tokens": 20, "output_tokens": 10},
        content=[
            {"type": "tool_use", "id": "tool", "name": "lookup", "input": tool_input}
        ],
    )


def _events(response, *, arguments=None):
    return [
        event.model_dump(mode="json", exclude_none=True)
        for event in _stream(response, tool_arguments=arguments)
    ]


def _invoke_wire(monkeypatch, message, events=None):
    def reply(_):
        if events is None:
            return httpx2.Response(200, json=message)
        wire = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)
        return httpx2.Response(200, headers={"Content-Type": "text/event-stream"}, content=wire)

    with anthropic.Anthropic(
        api_key="test", http_client=httpx2.Client(transport=httpx2.MockTransport(reply), trust_env=False)
    ) as client:
        monkeypatch.setattr(llm_module, "Anthropic", lambda **_: client)
        schema = yaml.safe_load(
            (Path(__file__).parents[1] / "models/llm" / f"{message['model']}.yaml").read_text()
        )
        yield from AnthropicLargeLanguageModel([AIModelEntity(**schema)]).invoke(
            model=message["model"], credentials={"anthropic_api_key": "test"},
            prompt_messages=[UserPromptMessage(content="Check")],
            model_parameters={"max_tokens": 1024}, stream=events is not None,
        )


@pytest.mark.parametrize(
    "stream,arguments,stop_reason",
    [
        (False, "", "max_tokens"),
        (False, '{"q":"a"}', "max_tokens"),
        (True, "", "max_tokens"),
        (True, '{"q":', "max_tokens"),
        (True, '{"q":', "tool_use"),
    ],
)
def test_incomplete_tool_arguments_raise_before_emitting_tool_calls(monkeypatch, stream, arguments, stop_reason):
    response = _tool_response(stop_reason, **({"q": "a"} if arguments else {}))
    events = _events(response, arguments=arguments) if stream else None
    calls = []
    with pytest.raises(InvokeError, match=f"incomplete tool arguments.*{stop_reason}"):
        for chunk in _invoke_wire(monkeypatch, response.model_dump(mode="json"), events):
            calls.extend(chunk.delta.message.tool_calls)
    assert calls == []


@pytest.mark.parametrize("case", ["early-eof", "open-tool", "open-thinking", "late-error"])
def test_calls_wait_for_a_complete_successful_stream(monkeypatch, case):
    response = _tool_response()
    events = _events(response)
    if case == "early-eof":
        events.pop()
    elif case == "open-tool":
        events = [event for event in events if event["type"] != "content_block_stop"]
    elif case == "open-thinking":
        events.insert(-2, {
            "type": "content_block_start", "index": 1,
            "content_block": {"type": "thinking", "thinking": "", "signature": ""},
        })
    else:
        events.append({"type": "error", "error": {"type": "overloaded_error", "message": "overloaded"}})
    calls = []
    with pytest.raises(InvokeError):
        for chunk in _invoke_wire(monkeypatch, response.model_dump(mode="json"), events):
            calls.extend(chunk.delta.message.tool_calls)
    assert calls == []


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("case", ["duplicate-id", "empty-name", "wrong-input", "refusal"])
def test_invalid_tool_batch_never_reaches_the_agent(monkeypatch, stream, case):
    response = _tool_response("refusal" if case == "refusal" else "tool_use")
    second = response.content[0].model_copy(update={
        "id": "tool" if case == "duplicate-id" else "second",
        "name": "" if case == "empty-name" else "other",
    })
    response.content.append(second)
    events = _events(response, arguments="[]" if case == "wrong-input" else None) if stream else None
    message = response.model_dump(mode="json")
    if case == "wrong-input":
        message["content"][1]["input"] = []
    calls = []
    with pytest.raises(InvokeError):
        for chunk in _invoke_wire(monkeypatch, message, events):
            calls.extend(chunk.delta.message.tool_calls)
    assert calls == []


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("arguments", ["", "{}", '{ "q" : "Paris" }'])
def test_complete_arguments_and_missing_ids_replay(monkeypatch, stream, arguments):
    expected = json.loads(arguments or "{}")
    response = _tool_response(**expected)
    response.content.append(response.content[0].model_copy(update={"id": "native"}))
    message = response.model_dump(mode="json")
    del message["content"][0]["id"]
    events = _events(response, arguments=arguments) if stream else None
    if events is not None:
        del events[1]["content_block"]["id"]
    chunks = list(_invoke_wire(monkeypatch, message, events))
    assert all(not chunk.delta.message.tool_calls for chunk in chunks[:-1])
    result = chunks[-1].delta.message
    first, second = result.tool_calls
    assert first.id and first.id != second.id == "native"
    assert [call.function.arguments for call in result.tool_calls] == [
        (arguments or "{}") if stream else json.dumps(expected)
    ] * 2
    replay = result.opaque_body["anthropic_content"]
    assert [block["input"] for block in replay] == [expected, expected]
    assert [block["id"] for block in replay] == [first.id, second.id]
