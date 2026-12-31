import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
import requests
from dify_plugin.core.utils.yaml_loader import load_yaml_file
from dify_plugin.entities.model import AIModelEntity
from dify_plugin.entities.model.llm import LLMResult, LLMResultChunk, LLMUsage
from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    PromptMessageTool,
    ToolPromptMessage,
    UserPromptMessage,
)
from dify_plugin.errors.model import InvokeError
from dify_plugin.invocations.model.llm import merge_llm_result_chunk
from oci._vendor.sseclient import SSEClient
from oci.base_client import BaseClient

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR))
from models.llm.llm import Convertor, OCILargeLanguageModel

ARGUMENTS = ['{ "city": "Paris", "n": 9007199254740993 }', '{"city":"Tokyo"}']
USAGE = {"promptTokens": 10, "completionTokens": 3, "totalTokens": 13}

MODEL_SCHEMAS = {
    "COHERE": "cohere/cohere.command-r-plus-08-2024.yaml",
    "COHEREV2": "cohere/cohere.command-a-vision.yaml",
    "GENERIC": "llama/meta.llama-4-scout-17b-16e-instruct.yaml",
}


def _native_call(api_format, arguments, *, call_id=None, name=None):
    function = {"arguments": arguments}
    if name is not None:
        function["name"] = name
    call = {"function": function} if api_format == "COHEREV2" else function
    if call_id is not None:
        call["id"] = call_id
    return {"type": "FUNCTION", **call}


def _response(api_format, model, *, with_tools):
    if api_format == "COHERE":
        calls = [
            {"name": "weather", "parameters": json.loads(arguments)}
            for arguments in ARGUMENTS
        ]
        chat = {
            "text": "" if with_tools else "done",
            "toolCalls": calls if with_tools else [],
            "finishReason": "COMPLETE",
        }
    else:
        calls = [
            _native_call(api_format, arguments, call_id=call_id, name="weather")
            for call_id, arguments in zip(("call_a", "call_b"), ARGUMENTS)
        ]
        message = {
            "role": "ASSISTANT",
            "content": [{"type": "TEXT", "text": "" if with_tools else "done"}],
            "toolCalls": calls if with_tools else [],
        }
        if api_format == "COHEREV2":
            chat = {
                "message": message,
                "finishReason": "TOOL_CALL" if with_tools else "COMPLETE",
            }
        else:
            chat = {
                "choices": [
                    {
                        "message": message,
                        "finishReason": "tool_calls" if with_tools else "stop",
                    }
                ]
            }
    return {
        "modelId": model,
        "chatResponse": {"apiFormat": api_format, **chat, "usage": USAGE},
    }


def _stream(api_format):
    if api_format == "COHERE":
        calls = [
            {"name": "weather", "parameters": json.loads(arguments)}
            for arguments in ARGUMENTS
        ]
        events = [{"finishReason": "COMPLETE", "toolCalls": calls}]
    else:
        parts = [
            _native_call(api_format, ARGUMENTS[0][:12], name="weather"),
            _native_call(api_format, "", call_id="call_a"),
            _native_call(
                api_format, ARGUMENTS[1][:8], call_id="call_b", name="weather"
            ),
            _native_call(api_format, ARGUMENTS[1][8:]),
            _native_call(api_format, ARGUMENTS[0][12:], call_id="call_a"),
        ]
        events = [{"message": {"toolCalls": [part]}} for part in parts]
        events.append(
            {"finishReason": "TOOL_CALL" if api_format == "COHEREV2" else "tool_calls"}
        )
    events[-1]["usage"] = {"promptTokens": 2, "totalTokens": 3}
    events.append({"usage": USAGE})
    return _sse_stream(events, b"data: [DONE]\n\n")


def _sse_stream(events, tail=b""):
    wire = (
        b"".join(b"data: " + json.dumps(event).encode() + b"\n\n" for event in events)
        + tail
    )
    response = requests.Response()
    response.status_code = 200
    response.headers["content-type"] = "text/event-stream"
    response.raw = io.BytesIO(wire)
    return SimpleNamespace(data=SSEClient(response))


@pytest.mark.parametrize("api_format", MODEL_SCHEMAS)
@pytest.mark.parametrize("stream", [False, True])
def test_same_function_calls_round_trip_through_native_requests(api_format, stream):
    schema = ROOT_DIR / "models" / "llm" / "models" / MODEL_SCHEMAS[api_format]
    model = schema.stem
    llm = OCILargeLanguageModel([AIModelEntity(**load_yaml_file(str(schema)))])
    llm._get_oci_credentials = lambda credentials: {}
    # Command A Vision accepts COHEREV2 history but does not advertise tool definitions.
    tools = (
        None
        if api_format == "COHEREV2"
        else [
            PromptMessageTool(
                name="weather",
                description="Weather",
                parameters={"type": "object", "properties": {}},
            )
        ]
    )
    base_client = object.__new__(BaseClient)
    base_client.complex_type_mappings = {}
    first = (
        _stream(api_format)
        if stream
        else SimpleNamespace(
            data=SimpleNamespace(
                text=json.dumps(_response(api_format, model, with_tools=True))
            )
        )
    )
    final = SimpleNamespace(
        data=SimpleNamespace(
            text=json.dumps(_response(api_format, model, with_tools=False))
        )
    )
    base_client.call_api = Mock(side_effect=[first, final])
    client = SimpleNamespace(base_client=base_client)
    prompts = [UserPromptMessage(content="Weather in both cities?")]
    with patch(
        "models.llm.llm.oci.generative_ai_inference.GenerativeAiInferenceClient",
        return_value=client,
    ):
        chunks = list(llm.invoke(model, {}, prompts, tools=tools, stream=stream))
        result = LLMResult(
            model=model,
            message=AssistantPromptMessage(content=""),
            usage=LLMUsage.empty_usage(),
        )
        for chunk in chunks:
            merge_llm_result_chunk(
                result, LLMResultChunk.model_validate_json(chunk.model_dump_json())
            )
        assert all(not chunk.delta.message.tool_calls for chunk in chunks[:-1])

        calls = result.message.tool_calls
        assert len(calls) == len({call.id for call in calls}) == 2
        assert all(call.id for call in calls)
        assert [call.function.name for call in calls] == ["weather", "weather"]
        assert [json.loads(call.function.arguments) for call in calls] == [
            json.loads(arguments) for arguments in ARGUMENTS
        ]
        if api_format != "COHERE":
            assert [call.id for call in calls] == ["call_a", "call_b"]
            assert [call.function.arguments for call in calls] == ARGUMENTS
        assert result.usage.total_tokens == 13

        prompts += [result.message] + [
            ToolPromptMessage(content=city, name="weather", tool_call_id=call.id)
            for city, call in zip(("Paris result", "Tokyo result"), calls)
        ]
        [final_chunk] = llm.invoke(model, {}, prompts, tools=tools, stream=False)
        assert final_chunk.delta.message.content == "done"

    request = json.loads(base_client.call_api.call_args.kwargs["body"])["chatRequest"]
    assert request["apiFormat"] == api_format
    if api_format == "COHERE":
        results = request["toolResults"]
        assert len(results) == 2
        assert [result["call"]["name"] for result in results] == ["weather", "weather"]
        assert [result["call"]["parameters"] for result in results] == [
            json.loads(arguments) for arguments in ARGUMENTS
        ]
        assert [result["outputs"] for result in results] == [
            [{"tool_results": "Paris result"}],
            [{"tool_results": "Tokyo result"}],
        ]
        assert len(request["chatHistory"]) == 2
    else:
        messages = request["messages"]
        assert [call["id"] for call in messages[1]["toolCalls"]] == [
            call.id for call in calls
        ]
        assert [
            call.get("function", call)["arguments"] for call in messages[1]["toolCalls"]
        ] == ARGUMENTS
        assert [message["toolCallId"] for message in messages[2:]] == [
            call.id for call in calls
        ]


def test_cohere_rejects_unmatched_tool_results():
    with pytest.raises(ValueError, match="Unknown tool call ID"):
        Convertor()._parse_prompt_message_to_cohere(
            ToolPromptMessage(content="result", name="weather", tool_call_id="missing")
        )


@pytest.mark.parametrize("api_format", MODEL_SCHEMAS)
def test_blocking_response_rejects_calls_cut_off_at_token_limit(api_format):
    model = Path(MODEL_SCHEMAS[api_format]).stem
    response = _response(api_format, model, with_tools=True)
    chat = response["chatResponse"]
    if api_format == "GENERIC":
        chat["choices"][0]["finishReason"] = "length"
    else:
        chat["finishReason"] = "MAX_TOKENS"
    with pytest.raises(InvokeError, match="stopped before completing"):
        OCILargeLanguageModel([])._handle_generate_response(model, {}, response, [])


@pytest.mark.parametrize(
    ("arguments", "finish", "name", "tail"),
    [
        ("", None, "weather", b""),
        ('{"city":', None, "weather", b""),
        ('{"city":"Paris"}', None, "weather", b""),
        ("{}", "length", "weather", b""),
        ("{}", "unknown", "weather", b""),
        ("", "tool_calls", "weather", b""),
        ('{"city":', "tool_calls", "weather", b""),
        ("[]", "tool_calls", "weather", b""),
        ("null", "tool_calls", "weather", b""),
        ("{}", "tool_calls", "", b""),
        ('{"city":', None, "weather", b'data: {"message":'),
        ("{}", "tool_calls", "weather", b'data: {"message":\n\n'),
    ],
)
def test_generic_sse_rejects_unfinished_or_invalid_calls(arguments, finish, name, tail):
    events = [
        {
            "message": {
                "toolCalls": [
                    {
                        "id": "call_a",
                        "name": name,
                        "arguments": arguments,
                    }
                ]
            }
        }
    ]
    if finish is not None:
        events.append({"finishReason": finish})
    llm = OCILargeLanguageModel([])
    response = llm._handle_generate_stream_response(
        "meta.test", {}, _sse_stream(events, tail), []
    )
    emitted = []
    with pytest.raises(InvokeError):
        for chunk in response:
            emitted.extend(chunk.delta.message.tool_calls)
    assert emitted == []


@pytest.mark.parametrize(
    ("parameters", "finish", "name"),
    [
        ({}, None, "ping"),
        ({}, "MAX_TOKENS", "ping"),
        ({}, "ERROR", "ping"),
        ({}, "ERROR_LIMIT", "ping"),
        ({}, "ERROR_TOXIC", "ping"),
        ({}, "USER_CANCEL", "ping"),
        ({}, "tool_calls", "ping"),
        ({}, "COMPLETE", ""),
        ([], "COMPLETE", "ping"),
        (None, "COMPLETE", "ping"),
    ],
)
def test_cohere_sse_rejects_unfinished_or_invalid_calls(parameters, finish, name):
    events = [
        {
            "toolCalls": [{"name": name, "parameters": parameters}],
            "finishReason": finish,
        }
    ]
    llm = OCILargeLanguageModel([])
    response = llm._handle_generate_stream_response(
        "cohere.test", {}, _sse_stream(events), []
    )
    emitted = []
    with pytest.raises(InvokeError):
        for chunk in response:
            emitted.extend(chunk.delta.message.tool_calls)
    assert emitted == []


@pytest.mark.parametrize("finish", ["stop", "tool_calls"])
@pytest.mark.parametrize("arguments", ["{}", " { } "])
def test_generic_sse_preserves_completed_zero_argument_calls(finish, arguments):
    events = [
        {
            "message": {
                "toolCalls": [{"id": "call_a", "name": "ping", "arguments": arguments}]
            }
        },
        {"finishReason": finish},
    ]
    llm = OCILargeLanguageModel([])
    chunks = list(
        llm._handle_generate_stream_response("meta.test", {}, _sse_stream(events), [])
    )
    assert [
        call.function.arguments
        for chunk in chunks
        for call in chunk.delta.message.tool_calls
    ] == [arguments]


def test_cohere_sse_accepts_completed_zero_argument_call():
    events = [
        {"toolCalls": [{"name": "ping", "parameters": {}}], "finishReason": "COMPLETE"}
    ]
    llm = OCILargeLanguageModel([])
    chunks = list(
        llm._handle_generate_stream_response("cohere.test", {}, _sse_stream(events), [])
    )
    assert [
        call.function.arguments
        for chunk in chunks
        for call in chunk.delta.message.tool_calls
    ] == ["{}"]
