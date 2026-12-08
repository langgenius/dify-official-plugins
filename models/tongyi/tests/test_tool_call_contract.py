import json

import pytest
import requests
from dashscope.api_entities.dashscope_response import (
    DashScopeAPIResponse,
    GenerationResponse,
)
from dashscope.api_entities.http_request import HttpRequest
from dify_plugin.entities.model.llm import LLMUsage
from dify_plugin.errors.model import InvokeError
from models.llm.llm import TongyiLargeLanguageModel


def response(calls, finish_reason="null", *, content=""):
    return GenerationResponse.from_api_response(
        DashScopeAPIResponse(
            status_code=200,
            output={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": content,
                            "tool_calls": calls,
                        },
                        "finish_reason": finish_reason,
                    }
                ]
            },
            usage={"input_tokens": 10, "output_tokens": 4},
        )
    )


@pytest.mark.parametrize("incremental", [False, True])
@pytest.mark.parametrize("with_ids", [False, True])
def test_complete_tool_calls_are_emitted_once_with_distinct_ids(incremental, with_ids):
    calls = [
        {
            "index": index,
            "type": "function",
            "function": {"name": "weather", "arguments": '{"city":"'},
        }
        for index in range(2)
    ]
    if with_ids:
        for index, call in enumerate(calls):
            call["id"] = f"call-{index}"
    continuation = [
        {
            "index": index,
            "function": {
                "arguments": f'{city}"}}' if incremental else json.dumps({"city": city})
            },
        }
        for index, city in enumerate(("Tokyo", "Paris"))
    ]
    llm = TongyiLargeLanguageModel([])
    llm._calc_response_usage = lambda *args: LLMUsage.empty_usage()
    chunks = list(
        llm._handle_generate_stream_response(
            "qwen",
            {},
            iter(
                [
                    response(calls),
                    response(continuation),
                    response([], "tool_calls"),
                    response([], "stop"),
                ]
            ),
            [],
            incremental,
        )
    )
    emitted = [call for chunk in chunks for call in chunk.delta.message.tool_calls]
    assert [chunk for chunk in chunks if chunk.delta.finish_reason] == [chunks[-1]]
    assert chunks[-1].delta.message.tool_calls == emitted
    assert len(emitted) == 2
    assert len({call.id for call in emitted}) == 2
    assert all(call.id for call in emitted)
    assert [json.loads(call.function.arguments) for call in emitted] == [
        {"city": "Tokyo"},
        {"city": "Paris"},
    ]
    if with_ids:
        assert [call.id for call in emitted] == ["call-0", "call-1"]


def test_unindexed_tool_calls_replace_the_whole_snapshot():
    current = {
        "id": "call-1",
        "type": "function",
        "function": {"name": "weather", "arguments": '{"city":"Tokyo"}'},
    }
    initial = [
        {**current, "function": {"name": "weather", "arguments": '{"city":'}},
        {**current, "id": "call-2"},
    ]
    llm = TongyiLargeLanguageModel([])
    llm._calc_response_usage = lambda *args: LLMUsage.empty_usage()
    chunks = llm._handle_generate_stream_response(
        "qwen", {}, iter([response(initial), response([current], "tool_calls")]), [], True
    )
    emitted = [call.model_dump() for chunk in chunks for call in chunk.delta.message.tool_calls]
    assert emitted == [current]


def test_blocking_calls_keep_native_ids_and_fill_missing_ids():
    llm = TongyiLargeLanguageModel([])
    llm._calc_response_usage = lambda *args: LLMUsage.empty_usage()
    calls = [
        {"type": "function", "function": {"name": "weather", "arguments": "{}"}}
        for _ in range(3)
    ]
    calls[0]["id"] = "call-0"
    result = llm._handle_generate_response(
        "qwen", {}, response(calls, "tool_calls", content=[]), []
    )
    ids = [call.id for call in result.message.tool_calls]
    assert ids[0] == "call-0"
    assert len(set(ids)) == 3
    assert all(ids)


@pytest.mark.parametrize(
    "finish_reason,arguments,name",
    [
        ("length", "{}", "weather"),
        ("content_filter", "{}", "weather"),
        (None, "{}", "weather"),
        ("tool_calls", '{"city":', "weather"),
        ("stop", "[]", "weather"),
        ("tool_calls", "{}", " "),
    ],
)
def test_blocking_tool_calls_require_complete_objects_and_success(finish_reason, arguments, name):
    llm = TongyiLargeLanguageModel([])
    llm._calc_response_usage = lambda *args: LLMUsage.empty_usage()
    calls = [
        {"id": "call-1", "type": "function", "function": {"name": name, "arguments": arguments}}
    ]
    with pytest.raises(InvokeError):
        llm._handle_generate_response("qwen", {}, response(calls, finish_reason), [])


@pytest.mark.parametrize(
    "error,detail",
    [
        (
            requests.exceptions.JSONDecodeError("Expecting value", "private-response-body", 0),
            "JSONDecodeError: Expecting value: line 1 column 1 (char 0)",
        ),
        (
            requests.exceptions.ChunkedEncodingError(
                "Broken stream: Authorization: Bearer test-key, body: private-request-body"
            ),
            "ChunkedEncodingError",
        ),
    ],
)
def test_stream_read_error_reports_safe_detail_and_withholds_tool_calls(error, detail, tmp_path):
    call = {"id": "call-0", "type": "function", "function": {"name": "weather", "arguments": "{}"}}

    def broken_stream():
        yield response([call], "tool_calls")
        raise error

    llm = TongyiLargeLanguageModel([])
    llm._calc_response_usage = lambda *args: LLMUsage.empty_usage()
    temp_file = tmp_path / "media.png"
    temp_file.touch()
    llm._temp_files.append(str(temp_file))
    chunks = llm._handle_generate_stream_response(
        "qwen", {"dashscope_api_key": "test-key"}, broken_stream(), [], True
    )
    with pytest.raises(InvokeError) as caught:
        next(chunks)
    assert type(caught.value) is InvokeError
    assert str(caught.value) == f"Failed to read streamed response: {detail}"
    assert caught.value.__cause__ is error
    assert not temp_file.exists()
    assert llm._temp_files == []


@pytest.mark.parametrize(
    "arguments,name,finish_reason,tail,succeeds",
    [
        (' { "city" : "Paris" } ', "weather", "tool_calls", "", True),
        ("{}", "weather", "stop", "", True),
        ("{ }", "weather", "tool_calls", "", True),
        ('{"city":', "weather", None, "", False),
        ("{}", "weather", None, "", False),
        ("", "weather", None, "", False),
        ('{"city":', "weather", "length", "", False),
        ("{}", "weather", "length", "", False),
        ("{}", "weather", "content_filter", "", False),
        ("", "weather", "tool_calls", "", False),
        ('{"city":', "weather", "tool_calls", "", False),
        ("[]", "weather", "tool_calls", "", False),
        ("null", "weather", "tool_calls", "", False),
        ("{}", "", "tool_calls", "", False),
        ("{}", "   ", "tool_calls", "", False),
        ("{}", "weather", None, 'data: {"broken":', False),
        ("{}", "weather", None, 'data: {"broken":\n\n', False),
        ("{}", "weather", "tool_calls", 'data: {"broken":\n\n', False),
        (
            "{}",
            "weather",
            "tool_calls",
            'event:error\nstatus:500\ndata: {"code":"InternalError","message":"failed"}\n\n',
            False,
        ),
    ],
)
def test_sse_tool_calls_require_complete_objects_and_success(
    monkeypatch, arguments, name, finish_reason, tail, succeeds
):
    call = {
        "index": 0,
        "id": "call-0",
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }

    def frame(calls, reason="null"):
        return {
            "output": {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": calls,
                        },
                        "finish_reason": reason,
                    }
                ]
            },
            "usage": {"input_tokens": 10, "output_tokens": 4},
        }

    frames = [frame([call])]
    if finish_reason:
        frames.append(frame([], finish_reason))
    response = requests.Response()
    response.status_code = 200
    response.headers["content-type"] = "text/event-stream"
    response._content = (
        "".join(f"data: {json.dumps(frame)}\n\n" for frame in frames) + tail
    ).encode()
    response._content_consumed = True
    request = HttpRequest("https://example.test/", "test", "POST", stream=True)
    decoded = (
        GenerationResponse.from_api_response(item)
        for item in request._handle_response(response)
    )
    llm = TongyiLargeLanguageModel([])
    llm._calc_response_usage = lambda *args: LLMUsage.empty_usage()
    chunks = llm._handle_generate_stream_response("qwen", {}, decoded, [], True)

    emitted = []
    if succeeds:
        for chunk in chunks:
            emitted.extend(chunk.delta.message.tool_calls)
        assert len(emitted) == 1
        assert emitted[0].id == "call-0"
        assert emitted[0].function.name == name
        assert emitted[0].function.arguments == arguments
    else:
        with pytest.raises(InvokeError):
            for chunk in chunks:
                emitted.extend(chunk.delta.message.tool_calls)
        assert emitted == []
