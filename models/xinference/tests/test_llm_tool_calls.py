import pytest
import tiktoken
from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    PromptMessageTool,
    ToolPromptMessage,
    UserPromptMessage,
)
from dify_plugin.errors.model import InvokeConnectionError
from openai.types.chat import ChatCompletion, ChatCompletionChunk

from models.llm.llm import XinferenceAILargeLanguageModel


@pytest.fixture
def model(monkeypatch):
    # One token per byte, with GPT-2's reserved marker, without downloading a vocabulary.
    encoding = tiktoken.Encoding(
        name="test",
        pat_str=".",
        mergeable_ranks={bytes([i]): i for i in range(256)},
        special_tokens={"<|endoftext|>": 256},
    )
    monkeypatch.setattr(tiktoken, "encoding_for_model", lambda _: encoding)
    instance = XinferenceAILargeLanguageModel(model_schemas=[])
    with instance.timing_context():
        yield instance


def call(call_id, arguments):
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": "lookup", "arguments": arguments},
    }


def chunk(content=None, calls=None, finish=None):
    delta = {"content": content, "tool_calls": calls}
    return ChatCompletionChunk(
        id="chat",
        model="test",
        created=0,
        object="chat.completion.chunk",
        choices=[{"index": 0, "delta": delta, "finish_reason": finish}],
    )


def stream(model, *chunks):
    results = model._handle_chat_stream_response(
        "test", {"completion_type": "chat"}, [], [], iter(chunks)
    )
    return [result.delta for result in results]


def blocking(model, message, finish, prompt=None, tools=None):
    response = ChatCompletion(
        id="chat",
        model="test",
        created=0,
        object="chat.completion",
        choices=[
            {"index": 0, "message": {"role": "assistant", **message}, "finish_reason": finish}
        ],
    )
    return model._handle_chat_generate_response(
        "test", {"completion_type": "chat"}, prompt or [], tools or [], response
    )


def test_parallel_calls_and_reversed_results_keep_their_ids(model):
    calls = [call("a", '{"city":"Paris"}'), call("b", '{"city":"北京"}')]
    assistant = AssistantPromptMessage(content="", tool_calls=calls)
    assistant.tool_calls[1].type = ""
    messages = [
        assistant,
        ToolPromptMessage(content="20 C", tool_call_id="b", name="lookup"),
        ToolPromptMessage(content="15 C", tool_call_id="a", name="lookup"),
    ]

    assert [model._convert_prompt_message_to_dict(m) for m in messages] == [
        {"role": "assistant", "content": "", "tool_calls": calls},
        {"role": "tool", "tool_call_id": "b", "name": "lookup", "content": "20 C"},
        {"role": "tool", "tool_call_id": "a", "name": "lookup", "content": "15 C"},
    ]


def test_token_count_includes_each_tool_call_argument_once(model):
    def count(first, second):
        calls = [call("a", first), call("b", second)]
        return model.get_num_tokens(
            "test", {}, [AssistantPromptMessage(content="", tool_calls=calls)]
        )

    short = "{}"
    long = r'{"query":"one\ntwo<|endoftext|>"}'
    difference = len(long) - len(short)
    baseline = count(short, short)
    assert count(long, short) == baseline + difference
    assert count(short, long) == baseline + difference
    assert count(long, long) == baseline + 2 * difference


def test_stream_keeps_interleaved_tool_calls_until_finish(model):
    results = stream(
        model,
        chunk("Looking"),
        chunk(calls=[dict(call(key, '{"city":"'), index=i) for i, key in enumerate(("a", "b"))]),
        chunk(calls=[{"index": 1, "function": {"arguments": '北京"}'}}]),
        chunk(calls=[{"index": 0, "function": {"arguments": 'Paris"}'}}]),
        chunk(" up", finish="tool_calls"),
    )
    assert "".join(r.message.content for r in results) == "Looking up"
    assert all(not r.message.tool_calls for r in results[:-1])
    calls = [call("a", '{"city":"Paris"}'), call("b", '{"city":"北京"}')]
    assert [c.model_dump() for c in results[-1].message.tool_calls] == calls
    full = AssistantPromptMessage(content="Looking up", tool_calls=calls)
    assert results[-1].usage.completion_tokens == model.get_num_tokens("test", {}, [full])


def test_tool_schema_only_counts_toward_prompt_usage(model):
    prompt = [UserPromptMessage(content="weather")]
    tools = [PromptMessageTool(name="lookup", description="Look up a city", parameters={})]
    result = blocking(model, {"content": "Sunny"}, "stop", prompt, tools)

    assert result.usage.prompt_tokens == model.get_num_tokens("test", {}, prompt, tools)
    assert result.usage.completion_tokens == model.get_num_tokens("test", {}, [result.message])


@pytest.mark.parametrize("finish", [None, "tool_calls"])
def test_reused_index_and_trailing_stop_do_not_merge_or_repeat_calls(model, finish):
    results = stream(
        model,
        chunk(calls=[dict(call("a", "{}"), index=0)], finish=finish),
        chunk(calls=[dict(call("b", "{}"), index=0)], finish=finish),
        chunk(finish="stop"),
    )
    assert [(c.id, c.function.arguments) for r in results for c in r.message.tool_calls] == [
        ("a", "{}"),
        ("b", "{}"),
    ]


@pytest.mark.parametrize("finish", ["length", "content_filter"])
def test_incomplete_tool_calls_are_counted_but_not_executed(model, finish):
    partial = call("a", '{"city":')
    (streamed,) = stream(model, chunk(calls=[dict(partial, index=0)]), chunk(finish=finish))
    blocked = blocking(model, {"tool_calls": [partial]}, finish)

    assert streamed.finish_reason == finish
    assert not streamed.message.tool_calls
    assert not blocked.message.tool_calls
    raw = AssistantPromptMessage(content="", tool_calls=[partial])
    expected = model.get_num_tokens("test", {}, [raw])
    assert streamed.usage.completion_tokens == blocked.usage.completion_tokens == expected


@pytest.mark.parametrize("previous_call", [False, True])
def test_missing_finish_does_not_release_partial_calls(model, previous_call):
    chunks = []
    if previous_call:
        chunks.append(chunk(calls=[dict(call("a", "{}"), index=0)], finish="tool_calls"))
    chunks.append(chunk(calls=[dict(call("b", '{"city":'), index=0)]))
    with pytest.raises(InvokeConnectionError):
        stream(model, *chunks)
