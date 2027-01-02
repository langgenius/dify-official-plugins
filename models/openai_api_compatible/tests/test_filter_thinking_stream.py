import json
from unittest.mock import patch

import pytest
from dify_plugin.entities.model.llm import LLMResultChunk, LLMResultChunkDelta, LLMUsage
from dify_plugin.entities.model.message import AssistantPromptMessage, UserPromptMessage

from models.llm.llm import OpenAILargeLanguageModel


def _chunk(index: int, content: str, finish_reason: str | None = None) -> LLMResultChunk:
    return LLMResultChunk(
        model="test-model",
        delta=LLMResultChunkDelta(
            index=index,
            message=AssistantPromptMessage(content=content),
            finish_reason=finish_reason,
        ),
    )


def _filter(*contents: str) -> list[LLMResultChunk]:
    model = OpenAILargeLanguageModel(model_schemas=[])
    chunks = (_chunk(index, content) for index, content in enumerate(contents))
    return list(model._filter_thinking_stream(chunks))


def _filtered_text(*contents: str) -> str:
    return "".join(chunk.delta.message.content for chunk in _filter(*contents))


def test_filter_thinking_stream_removes_think_tag_in_single_chunk():
    assert _filtered_text("<think>", "reasoning", "</think>", "\n\nanswer") == "answer"


def test_filter_thinking_stream_removes_think_tag_split_across_chunks():
    assert _filtered_text("<", "think", ">", "reasoning", "</think>", "\n\nanswer") == "answer"


def test_filter_thinking_stream_removes_think_tag_split_mid_tag():
    assert _filtered_text("<th", "ink>reasoning</th", "ink>answer") == "answer"


def test_filter_thinking_stream_skips_whitespace_chunks_after_think_tag():
    assert _filtered_text("<think>reasoning</think>", "\n", "\n", "answer") == "answer"


def test_filter_thinking_stream_keeps_whitespace_inside_answer():
    assert _filtered_text("<think>reasoning</think>answer", " ", "text") == "answer text"


def test_filter_thinking_stream_removes_consecutive_think_blocks():
    assert _filtered_text("<think>a</think>", "<think>b</think>", "answer") == "answer"


def test_filter_thinking_stream_keeps_content_starting_like_think_tag():
    assert _filtered_text("<", "b>bold</b>") == "<b>bold</b>"


def test_filter_thinking_stream_flushes_partial_tag_at_end_of_stream():
    assert _filtered_text("answer ", "<th") == "answer <th"


def test_filter_thinking_stream_flushes_partial_tag_before_final_chunk():
    model = OpenAILargeLanguageModel(model_schemas=[])
    chunks = [_chunk(0, "answer "), _chunk(1, "<"), _chunk(2, "", finish_reason="stop")]

    result = list(model._filter_thinking_stream(iter(chunks)))

    assert [(c.delta.message.content, c.delta.finish_reason) for c in result] == [
        ("answer ", None),
        ("<", None),
        ("", "stop"),
    ]


def test_filter_thinking_stream_keeps_content_without_think_tag():
    assert _filtered_text("plain", " answer") == "plain answer"


def test_filter_thinking_stream_drops_unclosed_split_think_tag():
    assert _filtered_text("<", "think>", "reasoning") == ""


@pytest.mark.parametrize(
    "text, expected",
    [
        ("pre<think>a</think>mid<think>b</think>post", "premidpost"),
        ("<think>a</think>mid<think>b</think>post", "midpost"),
        ("正文<think>一</think> \n<think>二</think>\t答案", "正文答案"),
        ("a <<think>hidden</think>b <th", "a <b <th"),
    ],
)
def test_filter_removes_all_blocks_regardless_of_chunk_boundaries(text, expected):
    assert _filtered_text(text) == expected
    assert _filtered_text(*text) == expected
    for split in range(1, len(text)):
        assert _filtered_text(text[:split], text[split:]) == expected


@pytest.mark.parametrize("marker", ["```", "~~~~"])
def test_filter_keeps_fenced_examples_and_ignores_quoted_closing_tags(marker):
    code = f"{marker}xml\n<think>literal</think>\n  {marker}\n"
    example = "Example:\n  " + code
    nested = f"{marker}markdown\n" + code
    hidden = f"<think>\n{marker}\n</think>\n{marker}\nstill hidden</think>\n"
    for text, expected in [
        (example + "done", example + "done"),
        (nested + "<think>secret</think>done", nested + "done"),
        ("before" + hidden + "after", "beforeafter"),
        (example + hidden + "after", example + "after"),
        ("<think>draft</think>" + code + hidden + "after", code + "after"),
    ]:
        assert _filtered_text(text) == expected
        assert _filtered_text(*text) == expected
        assert OpenAILargeLanguageModel._strip_think_blocks(text) == expected


@pytest.mark.parametrize("marker", ["`", "``"])
def test_filter_keeps_inline_examples_without_exposing_reasoning(marker):
    example = f"Use {marker}<think>{marker} to open the block. "
    text = example + f"<think>Quote {marker}</think>{marker} in code.</think>answer"
    assert _filtered_text(text) == example + "answer"
    assert _filtered_text(*text) == example + "answer"
    assert OpenAILargeLanguageModel._strip_think_blocks(text) == example + "answer"


def test_filter_keeps_terminal_metadata_once_even_if_text_is_hidden():
    model = OpenAILargeLanguageModel(model_schemas=[])
    chunks = [_chunk(0, "a<think>one</think>b"), _chunk(1, "<think>two</think>", "stop")]
    chunks[-1].delta.usage = LLMUsage.empty_usage()
    result = list(model._filter_thinking_stream(iter(chunks)))

    assert "".join(chunk.delta.message.content for chunk in result) == "ab"
    assert [c.delta.finish_reason for c in result if c.delta.finish_reason] == ["stop"]
    assert [c.delta.usage for c in result if c.delta.usage] == [chunks[-1].delta.usage]


def _invoke(message, stream, *, reported_tokens=5, **params):
    usage = {"prompt_tokens": 10}
    if reported_tokens is not None:
        usage["completion_tokens"] = reported_tokens
    with patch("requests.post") as post:
        response = post.return_value
        response.status_code = 200
        response.json.return_value = {"choices": [{"message": message}], "usage": usage}
        deltas = [{k: v for k, v in message.items() if k != "content"}]
        deltas.extend({"content": char} for char in message["content"])
        response.iter_lines.return_value = [
            json.dumps({"choices": [{"delta": delta}]}) for delta in deltas
        ] + [json.dumps({"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": usage})]
        result = OpenAILargeLanguageModel(model_schemas=[]).invoke(
            model="test-model",
            credentials={
                "mode": "chat",
                "endpoint_url": "https://example.test/v1/",
                "agent_thought_support": "supported",
                "structured_output_support": "native",
            },
            prompt_messages=[UserPromptMessage(content="Return the example")],
            model_parameters={"enable_thinking": False, **params},
            stream=stream,
        )
        chunks = list(result)
        text = "".join(chunk.delta.message.content for chunk in chunks)
        return text, chunks[-1].delta.usage.completion_tokens


@pytest.mark.parametrize("response_format", [None, "json_object", "json_schema"])
@pytest.mark.parametrize("stream", [False, True])
def test_json_answer_preserves_literal_tags_after_reasoning(response_format, stream):
    answer = {"example": '"<think>literal</think>"', "marker": "<think>", "ok": True}
    text = '<think>{"example":"draft"}</think>\n' + json.dumps(answer)
    params = {"response_format": response_format} if response_format else {}
    if response_format == "json_schema":
        params["json_schema"] = '{"type":"object"}'
    content, tokens = _invoke({"content": text}, stream, **params)
    assert json.loads(content) == answer
    assert tokens == 5


@pytest.mark.parametrize("field", ["reasoning", "reasoning_content"])
@pytest.mark.parametrize("stream", [False, True])
def test_separate_reasoning_cannot_change_how_the_answer_is_parsed(field, stream):
    example = "~~~xml\n<think>literal</think>\n~~~\n"
    message = {field: "~~~python\nx = 1", "content": example + "<think>draft</think>done"}
    assert _invoke(message, stream) == (example + "done", 5)


@pytest.mark.parametrize("stream", [False, True])
def test_missing_usage_counts_separate_reasoning_without_displaying_it(stream):
    message = {"reasoning": " idea" * 50, "content": "answer"}
    content, tokens = _invoke(message, stream, reported_tokens=None)
    assert content == "answer"
    assert tokens > 1
