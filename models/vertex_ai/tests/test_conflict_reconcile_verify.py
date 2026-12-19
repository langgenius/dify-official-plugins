"""Independent regression probes for the PR #4443 conflict reconciliation."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml
from dify_plugin.entities.model import AIModelEntity
from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    PromptMessageContentType,
    UserPromptMessage,
)
from google.genai import types

from models.llm import llm as llm_module


@pytest.mark.parametrize(
    "location,expected_location",
    [("us", "us"), ("asia-northeast1", "global")],
)
def test_gemini_4_argon_routing_and_sampling(monkeypatch, location, expected_location):
    client = SimpleNamespace(
        models=SimpleNamespace(generate_content=Mock(return_value=object()))
    )
    client_factory = Mock(return_value=client)
    monkeypatch.setattr(llm_module.genai, "Client", client_factory)

    model = llm_module.VertexAiLargeLanguageModel([])
    monkeypatch.setattr(model, "_handle_generate_response", lambda *args: object())
    result = model._generate(
        "gemini-4-argon",
        {"vertex_project_id": "test-project", "vertex_location": location},
        [UserPromptMessage(content="hello")],
        {
            "temperature": 0.7,
            "top_p": 0.9,
            "top_k": 40,
            "thinking_budget": 1024,
            "thinking_level": "Medium",
        },
        stream=False,
    )

    assert result is not None
    assert client_factory.call_args.kwargs["location"] == expected_location
    config = client.models.generate_content.call_args.kwargs["config"]
    assert config.temperature is None
    assert config.top_p is None
    assert config.top_k is None
    assert config.thinking_config.thinking_budget is None
    assert config.thinking_config.thinking_level == types.ThinkingLevel.MEDIUM


def test_stream_usage_only_terminal_event_yields_one_terminal_chunk():
    model = llm_module.VertexAiLargeLanguageModel([])
    first = types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(role="model", parts=[types.Part(text="answer")]),
                finish_reason=None,
            )
        ]
    )
    terminal = types.GenerateContentResponse(
        candidates=[types.Candidate(content=None, finish_reason=types.FinishReason.STOP)],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=5,
            candidates_token_count=2,
        ),
    )

    chunks = list(
        model._handle_generate_stream_response(
            "gemini-2.5-flash",
            {"vertex_project_id": "test-project", "vertex_location": "us-central1"},
            iter([first, terminal]),
            [UserPromptMessage(content="hello")],
            "",
            Mock(),
        )
    )

    terminal_chunks = [chunk for chunk in chunks if chunk.delta.finish_reason]
    assert len(terminal_chunks) == 1
    assert terminal_chunks[0].delta.finish_reason == str(types.FinishReason.STOP)
    assert terminal_chunks[0].delta.usage is not None
    assert terminal_chunks[0].delta.usage.prompt_tokens == 5
    assert terminal_chunks[0].delta.usage.completion_tokens == 2


def test_stream_thought_is_closed_before_tool_call():
    model = llm_module.VertexAiLargeLanguageModel([])
    thought = types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(role="model", parts=[types.Part(text="reasoning", thought=True)]),
                finish_reason=None,
            )
        ]
    )
    tool_call = types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part(
                            function_call=types.FunctionCall(name="lookup", args={"key": "value"})
                        )
                    ],
                ),
                finish_reason=types.FinishReason.STOP,
            )
        ],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=3,
            candidates_token_count=1,
        ),
    )

    chunks = list(
        model._handle_generate_stream_response(
            "gemini-2.5-flash",
            {"vertex_project_id": "test-project", "vertex_location": "us-central1"},
            iter([thought, tool_call]),
            [UserPromptMessage(content="hello")],
            "",
            Mock(),
        )
    )

    thought_chunk = chunks[0]
    terminal_chunk = chunks[-1]
    assert thought_chunk.delta.message.content.startswith("<think>")
    assert terminal_chunk.delta.message.content.endswith("</think>")
    assert terminal_chunk.delta.message.tool_calls[0].function.name == "lookup"
    assert terminal_chunk.delta.finish_reason == str(types.FinishReason.STOP)


def _collect(model, model_name, credentials, chunks):
    return list(
        model._handle_generate_stream_response(
            model_name,
            credentials,
            iter(chunks),
            [UserPromptMessage(content="hello")],
            "",
            Mock(),
        )
    )


def _usage_metadata():
    return types.GenerateContentResponseUsageMetadata(
        prompt_token_count=100,
        cached_content_token_count=20,
        candidates_token_count=8,
        thoughts_token_count=2,
    )


def test_stream_fallback_usage_matches_gemini4_pricing():
    # Stream ends without a finish chunk: the fallback terminal chunk must
    # price usage exactly like _gemini_usage (us regional uplift + cache
    # discount), not at plain global rates.
    schema = AIModelEntity(
        **yaml.safe_load((Path(__file__).parents[1] / "models/llm/gemini-4-neon.yaml").read_text())
    )
    model = llm_module.VertexAiLargeLanguageModel([schema])
    credentials = {"vertex_project_id": "test-project", "vertex_location": "us"}
    prompt_messages = [UserPromptMessage(content="hello")]
    metadata = _usage_metadata()
    expected = model._gemini_usage(
        "gemini-4-neon",
        credentials,
        SimpleNamespace(usage_metadata=metadata),
        prompt_messages,
        AssistantPromptMessage(content="answer"),
    )
    chunk = types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(role="model", parts=[types.Part(text="answer")]),
                finish_reason=None,
            )
        ],
        usage_metadata=metadata,
    )
    chunks = _collect(model, "gemini-4-neon", credentials, [chunk])
    fallback = chunks[-1]
    assert fallback.delta.finish_reason is None
    assert fallback.delta.usage.prompt_tokens == expected.prompt_tokens
    assert fallback.delta.usage.completion_tokens == expected.completion_tokens
    assert fallback.delta.usage.prompt_price == expected.prompt_price
    assert fallback.delta.usage.completion_price == expected.completion_price
    assert fallback.delta.usage.total_price == expected.total_price


def test_stream_thought_closed_before_terminal_image():
    # Thought text streamed earlier, terminal part is a non-thought image:
    # the terminal list content must still close the think block.
    model = llm_module.VertexAiLargeLanguageModel([])
    credentials = {"vertex_project_id": "test-project", "vertex_location": "us-central1"}
    thought = types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(role="model", parts=[types.Part(text="reasoning", thought=True)]),
                finish_reason=None,
            )
        ]
    )
    image = types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(
                    role="model",
                    parts=[types.Part(inline_data=types.Blob(mime_type="image/png", data=b"png-bytes"))],
                ),
                finish_reason=types.FinishReason.STOP,
            )
        ],
        usage_metadata=_usage_metadata(),
    )
    chunks = _collect(model, "gemini-2.5-flash", credentials, [thought, image])
    terminal = chunks[-1]
    content = terminal.delta.message.content
    assert isinstance(content, list)
    assert content[0].type == PromptMessageContentType.IMAGE
    assert content[-1].data.endswith("</think>")
    assert terminal.delta.finish_reason == str(types.FinishReason.STOP)


def test_stream_thought_image_part_is_skipped():
    model = llm_module.VertexAiLargeLanguageModel([])
    credentials = {"vertex_project_id": "test-project", "vertex_location": "us-central1"}
    thought_image = types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part(
                            inline_data=types.Blob(mime_type="image/png", data=b"png-bytes"),
                            thought=True,
                        )
                    ],
                ),
                finish_reason=None,
            )
        ]
    )
    text = types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(role="model", parts=[types.Part(text="done")]),
                finish_reason=types.FinishReason.STOP,
            )
        ],
        usage_metadata=_usage_metadata(),
    )
    chunks = _collect(model, "gemini-2.5-flash", credentials, [thought_image, text])
    assert [chunk.delta.message.content for chunk in chunks] == ["done"]
    assert chunks[-1].delta.finish_reason == str(types.FinishReason.STOP)


def test_stream_thought_image_as_last_part_still_terminates():
    # The skipped part is the last part of a finish chunk: no in-loop terminal
    # yield happens, so the fallback must emit the single usage-bearing chunk.
    model = llm_module.VertexAiLargeLanguageModel([])
    credentials = {"vertex_project_id": "test-project", "vertex_location": "us-central1"}
    chunk = types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part(text="done"),
                        types.Part(
                            inline_data=types.Blob(mime_type="image/png", data=b"png-bytes"),
                            thought=True,
                        ),
                    ],
                ),
                finish_reason=types.FinishReason.STOP,
            )
        ],
        usage_metadata=_usage_metadata(),
    )
    chunks = _collect(model, "gemini-2.5-flash", credentials, [chunk])
    usage_chunks = [c for c in chunks if c.delta.usage]
    assert len(usage_chunks) == 1
    assert usage_chunks[0].delta.finish_reason == str(types.FinishReason.STOP)
    assert all(not isinstance(c.delta.message.content, list) for c in chunks)


def test_stream_thought_false_closes_think_block():
    model = llm_module.VertexAiLargeLanguageModel([])
    credentials = {"vertex_project_id": "test-project", "vertex_location": "us-central1"}
    chunks_in = [
        types.GenerateContentResponse(
            candidates=[
                types.Candidate(
                    content=types.Content(role="model", parts=[types.Part(text="reasoning", thought=True)]),
                    finish_reason=None,
                )
            ]
        ),
        types.GenerateContentResponse(
            candidates=[
                types.Candidate(
                    content=types.Content(role="model", parts=[types.Part(text="answer", thought=False)]),
                    finish_reason=None,
                )
            ]
        ),
        types.GenerateContentResponse(
            candidates=[
                types.Candidate(
                    content=types.Content(role="model", parts=[types.Part(text="!", thought=False)]),
                    finish_reason=types.FinishReason.STOP,
                )
            ],
            usage_metadata=_usage_metadata(),
        ),
    ]
    chunks = _collect(model, "gemini-2.5-flash", credentials, chunks_in)
    joined = "".join(str(c.delta.message.content) for c in chunks)
    assert joined == "<think>\n\nreasoning\n\n</think>answer!"


def test_stream_fallback_without_metadata_estimates_all_emitted_parts(monkeypatch):
    # No usage_metadata anywhere and the final part is a skipped thought
    # image: the fallback completion estimate must still cover every emitted
    # text part, not just the last one.
    model = llm_module.VertexAiLargeLanguageModel([])
    token_calls = []

    def fake_num_tokens(_model, _credentials, messages):
        token_calls.append(messages)
        return sum(len(m.content) for m in messages if isinstance(m.content, str))

    monkeypatch.setattr(model, "get_num_tokens", fake_num_tokens)
    credentials = {"vertex_project_id": "test-project", "vertex_location": "us-central1"}
    chunks_in = [
        types.GenerateContentResponse(
            candidates=[
                types.Candidate(
                    content=types.Content(role="model", parts=[types.Part(text="hello ")]),
                    finish_reason=None,
                )
            ]
        ),
        types.GenerateContentResponse(
            candidates=[
                types.Candidate(
                    content=types.Content(role="model", parts=[types.Part(text="world")]),
                    finish_reason=None,
                )
            ]
        ),
        types.GenerateContentResponse(
            candidates=[
                types.Candidate(
                    content=types.Content(
                        role="model",
                        parts=[
                            types.Part(
                                function_call=types.FunctionCall(name="lookup", args={"key": "value"})
                            )
                        ],
                    ),
                    finish_reason=None,
                )
            ]
        ),
        types.GenerateContentResponse(
            candidates=[
                types.Candidate(
                    content=types.Content(
                        role="model",
                        parts=[
                            types.Part(
                                inline_data=types.Blob(mime_type="image/png", data=b"png-bytes"),
                                thought=True,
                            )
                        ],
                    ),
                    finish_reason=types.FinishReason.STOP,
                )
            ]
        ),
    ]
    chunks = _collect(model, "gemini-2.5-flash", credentials, chunks_in)
    fallback = chunks[-1]
    assert fallback.delta.usage is not None
    assert fallback.delta.usage.prompt_tokens == len("hello")
    # Completion estimated from ONE flattened assistant message (no per-delta
    # "model:" framing), with tool-call arguments folded into its text.
    completion_messages = token_calls[1]
    assert len(completion_messages) == 1
    flattened = completion_messages[0]
    assert flattened.content.startswith("hello world")
    assert "lookup" in flattened.content
    assert '"key": "value"' in flattened.content
    assert [tc.function.name for tc in flattened.tool_calls] == ["lookup"]
    assert fallback.delta.usage.completion_tokens == len(flattened.content)
    assert fallback.delta.usage.completion_tokens > 0
    assert fallback.delta.finish_reason == str(types.FinishReason.STOP)


def test_flattened_stream_estimate_uses_single_model_prefix():
    # Real converter path (no tokenizer): the flattened representation must
    # produce exactly one "model:" framing and retain tool-call arguments.
    model = llm_module.VertexAiLargeLanguageModel([])
    emitted = [
        AssistantPromptMessage(content="hello "),
        AssistantPromptMessage(
            content="",
            tool_calls=[
                AssistantPromptMessage.ToolCall(
                    id="lookup::sig",
                    type="function",
                    function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                        name="lookup", arguments='{"key": "value"}'
                    ),
                )
            ],
        ),
    ]
    flattened = model._flatten_emitted_stream_messages(emitted)
    text = model._convert_messages_to_prompt([flattened])
    assert text.count("\n\nmodel:") == 1
    assert "hello" in text
    assert '"key": "value"' in text
