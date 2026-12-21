"""No empty <think></think> block when reasoning text is empty.

With adaptive thinking and thinking display "omitted" (the default on Claude 5),
Bedrock still sends reasoningContent, but without thinking text. The handler used
to open a <think> block on the first reasoning delta even when its text was
empty, so every answer started with "<think>\\n\\n</think>". This breaks callers
that parse the answer as JSON (structured output).
"""

from __future__ import annotations

import importlib
from types import SimpleNamespace

from dify_plugin.entities.model.llm import LLMUsage

llm_mod = importlib.import_module("models.llm.llm")
BedrockLLM = llm_mod.BedrockLargeLanguageModel

MODEL = "global.anthropic.claude-sonnet-5-5"


def _stub():
    usage = LLMUsage.empty_usage()
    return SimpleNamespace(_calc_response_usage=lambda *args: usage)


def _reasoning(index, **fields):
    return {"contentBlockDelta": {"contentBlockIndex": index, "delta": {"reasoningContent": fields}}}


def _text(index, text):
    return {"contentBlockDelta": {"contentBlockIndex": index, "delta": {"text": text}}}


def _stop(index):
    return {"contentBlockStop": {"contentBlockIndex": index}}


_START = {"messageStart": {"role": "assistant"}}
_END = {"messageStop": {"stopReason": "end_turn"}}
_META = {"metadata": {"usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2}}}


def _stream_text(events):
    chunks = list(
        BedrockLLM._handle_converse_stream_response(_stub(), MODEL, {}, {"stream": events}, [])
    )
    return "".join(c.delta.message.content or "" for c in chunks)


def test_stream_empty_reasoning_text_adds_no_think_block():
    events = [
        _START,
        _reasoning(0, text=""),
        _reasoning(0, signature="sig"),
        _stop(0),
        _text(1, '{"a": 1}'),
        _stop(1),
        _END,
        _META,
    ]
    assert _stream_text(events) == '{"a": 1}'


def test_stream_signature_only_reasoning_adds_no_think_block():
    events = [_START, _reasoning(0, signature="sig"), _stop(0), _text(1, "answer"), _stop(1), _END, _META]
    assert _stream_text(events) == "answer"


def test_stream_with_reasoning_text_is_unchanged():
    events = [
        _START,
        _reasoning(0, text=""),
        _reasoning(0, text="Let me think."),
        _reasoning(0, signature="sig"),
        _stop(0),
        _text(1, "answer"),
        _stop(1),
        _END,
        _META,
    ]
    assert _stream_text(events) == "<think>\nLet me think.\n</think>answer"


def test_fold_skips_empty_reasoning_text():
    content = [
        {"reasoningContent": {"reasoningText": {"text": "", "signature": "sig"}}},
        {"text": "answer"},
    ]
    filtered, prefix = BedrockLLM._fold_reasoning_content(content)
    assert prefix == ""
    assert filtered == [{"text": "answer"}]


def test_fold_keeps_non_empty_reasoning_text():
    content = [
        {"reasoningContent": {"reasoningText": {"text": "", "signature": "sig"}}},
        {"reasoningContent": {"reasoningText": {"text": "thinking", "signature": "sig"}}},
        {"text": "answer"},
    ]
    filtered, prefix = BedrockLLM._fold_reasoning_content(content)
    assert prefix == "<think>\nthinking\n</think>\n"
    assert filtered == [{"text": "answer"}]
