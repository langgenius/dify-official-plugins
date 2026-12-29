from __future__ import annotations

import json

import httpx2
import pytest
from openai import OpenAI

from models.llm import stream as response_stream


class ResponseBody(httpx2.SyncByteStream):
    def __init__(self, terminal):
        self.terminal = terminal
        self.done_read = False
        self.closed_after_done = []

    def __iter__(self):
        yield b'data: {"type":"response.output_text.delta","delta":"hello"}\n\n'
        event = {
            "type": f"response.{self.terminal['status']}",
            "response": self.terminal,
        }
        yield f"data: {json.dumps(event)}\n\n".encode()
        self.done_read = True
        yield b"data: [DONE]\n\n"

    def close(self):
        self.closed_after_done.append(self.done_read)


@pytest.mark.parametrize(
    ("status", "reason", "finish_reason"),
    [("completed", None, "stop"), ("incomplete", "max_output_tokens", "length")],
)
def test_terminal_event_consumes_done_before_closing_sdk_response(
    status, reason, finish_reason, llm, prompt_messages
):
    body = ResponseBody(
        {
            "id": "resp-test",
            "object": "response",
            "created_at": 0,
            "model": "gpt-5.6",
            "status": status,
            "output": [],
            "incomplete_details": {"reason": reason} if reason else None,
            "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
        }
    )

    def respond(request):
        return httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, stream=body
        )

    with httpx2.Client(transport=httpx2.MockTransport(respond)) as http:
        with OpenAI(api_key="test-key", http_client=http) as client:
            chunks = list(
                response_stream.generate(
                    llm, client, "gpt-5.6", {}, prompt_messages, {}, None, None, None
                )
            )

    assert body.done_read
    assert body.closed_after_done and all(body.closed_after_done)
    assert (
        "".join(chunk.delta.message.get_text_content() for chunk in chunks) == "hello"
    )
    terminals = [chunk for chunk in chunks if chunk.delta.finish_reason is not None]
    assert len(terminals) == 1
    assert terminals[0].delta.finish_reason == finish_reason
    llm._calc_response_usage.assert_called_once_with("gpt-5.6", {}, 1, 1)
