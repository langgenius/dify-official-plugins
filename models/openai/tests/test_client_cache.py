from __future__ import annotations

import json

import httpx2
import pytest
import gevent
from openai import OpenAI
from dify_plugin.errors.model import InvokeConnectionError

from models.llm import llm as llm_module
from models.llm._client_cache import ClientCache


@pytest.fixture
def clients(monkeypatch):
    created = []
    requests = []

    def respond(request):
        requests.append(request)
        gevent.sleep(0)
        if json.loads(request.content).get("stream"):
            chunk = {
                "id": "chatcmpl-stream",
                "object": "chat.completion.chunk",
                "created": 0,
                "model": "gpt-4o-mini",
                "choices": [
                    {"index": 0, "delta": {"content": "hello"}, "finish_reason": None}
                ],
            }
            text = f"data: {json.dumps(chunk)}\n\n"
            if request.headers["Authorization"] != "Bearer broken-stream":
                chunk["choices"][0].update(delta={}, finish_reason="stop")
                chunk["usage"] = {
                    "prompt_tokens": 1,
                    "completion_tokens": 1,
                    "total_tokens": 2,
                }
                text += f"data: {json.dumps(chunk)}\n\n"
            return httpx2.Response(
                200,
                text=text + "data: [DONE]\n\n",
                headers={"content-type": "text/event-stream"},
            )
        if request.url.path.endswith("/responses"):
            return httpx2.Response(
                200,
                json={
                    "id": "resp-test",
                    "object": "response",
                    "created_at": 0,
                    "model": "gpt-4o-mini",
                    "status": "completed",
                    "output": [
                        {
                            "type": "message",
                            "id": "msg-test",
                            "role": "assistant",
                            "status": "completed",
                            "content": [
                                {
                                    "type": "output_text",
                                    "text": "hello",
                                    "annotations": [],
                                }
                            ],
                        }
                    ],
                    "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
                },
            )
        return httpx2.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "created": 0,
                "model": "gpt-4o-mini",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "hello"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 1,
                    "completion_tokens": 1,
                    "total_tokens": 2,
                },
            },
        )

    def create(**kwargs):
        gevent.sleep(0)
        client = OpenAI(
            **kwargs,
            http_client=httpx2.Client(transport=httpx2.MockTransport(respond)),
        )
        created.append(client)
        return client

    monkeypatch.setattr(llm_module, "OpenAI", create)
    yield created, requests
    for client in created:
        client.close()


def invoke(llm, prompt_messages, **credentials):
    return llm._invoke(
        "gpt-4o-mini",
        {"openai_api_key": "test-key", "api_protocol": "chat", **credentials},
        prompt_messages,
        {},
        stream=False,
    )


def test_repeated_invocations_reuse_client(llm, prompt_messages, clients):
    created, requests = clients
    first = invoke(llm, prompt_messages, openai_api_base="https://example.test")
    second = invoke(llm, prompt_messages, openai_api_base="https://example.test/v1/")

    assert first.message.content == second.message.content == "hello"
    assert len(requests) == 2
    assert len(created) == 1
    assert not created[0].is_closed()


@pytest.mark.parametrize(
    "changed",
    [
        {"openai_api_key": "rotated-key"},
        {"openai_api_base": "https://other.test/v1"},
        {"openai_organization": "other-org"},
    ],
)
def test_changed_credentials_are_isolated(llm, prompt_messages, clients, changed):
    created, requests = clients
    invoke(llm, prompt_messages)
    invoke(llm, prompt_messages, **changed)

    assert len(created) == 2
    assert (
        json.loads(requests[0].content)["messages"]
        == json.loads(requests[1].content)["messages"]
    )
    if "openai_api_key" in changed:
        assert requests[1].headers["Authorization"] == "Bearer rotated-key"
    if "openai_organization" in changed:
        assert requests[1].headers["OpenAI-Organization"] == "other-org"


def test_credential_validation_still_uses_fresh_client(llm, prompt_messages, clients):
    created, requests = clients
    invoke(llm, prompt_messages)
    credentials = {"openai_api_key": "test-key", "api_protocol": "chat"}
    llm.validate_credentials("gpt-4o-mini", credentials)
    llm.validate_credentials("gpt-4o-mini", credentials)

    assert len(created) == len(requests) == 3


def stream(llm, prompt_messages, key="test-key"):
    return llm._invoke(
        "gpt-4o-mini",
        {"openai_api_key": key, "api_protocol": "chat"},
        prompt_messages,
        {},
        stream=True,
    )


def test_responses_and_chat_reuse_the_same_client(llm, prompt_messages, clients):
    invoke(llm, prompt_messages)
    result = invoke(llm, prompt_messages, api_protocol="responses")
    assert result.message.content == "hello"
    assert len(clients[0]) == 1
    assert [request.url.path for request in clients[1]] == [
        "/v1/chat/completions",
        "/v1/responses",
    ]


@pytest.mark.parametrize("finish", ["exhaust", "close", "error"])
def test_eviction_waits_for_active_stream(
    llm, prompt_messages, clients, monkeypatch, finish
):
    monkeypatch.setattr(llm_module, "_CLIENT_CACHE", ClientCache(capacity=1))
    source = stream(
        llm, prompt_messages, "broken-stream" if finish == "error" else "test-key"
    )
    assert next(source).delta.message.content == "hello"
    active = clients[0][0]

    invoke(llm, prompt_messages, openai_api_key="other-key")
    assert not active.is_closed()
    if finish == "exhaust":
        assert list(source)[-1].delta.finish_reason == "stop"
    elif finish == "close":
        source.close()
    else:
        with pytest.raises(InvokeConnectionError):
            list(source)
    assert active.is_closed()
    assert not clients[0][1].is_closed()


def test_shared_client_waits_for_last_stream(
    llm, prompt_messages, clients, monkeypatch
):
    monkeypatch.setattr(llm_module, "_CLIENT_CACHE", ClientCache(capacity=1))
    first = stream(llm, prompt_messages)
    second = stream(llm, prompt_messages)
    next(first)
    next(second)
    assert len(clients[0]) == 1
    active = clients[0][0]
    invoke(llm, prompt_messages, openai_api_key="other-key")
    first.close()
    assert not active.is_closed()
    second.close()
    assert active.is_closed()


def test_idle_eviction_closes_client(llm, prompt_messages, clients, monkeypatch):
    monkeypatch.setattr(llm_module, "_CLIENT_CACHE", ClientCache(capacity=1))
    invoke(llm, prompt_messages)
    invoke(llm, prompt_messages, openai_api_key="other-key")
    assert clients[0][0].is_closed()
    invoke(llm, prompt_messages, openai_api_key="other-key")
    assert len(clients[0]) == 2


def test_eviction_keeps_recently_used_client(
    llm, prompt_messages, clients, monkeypatch
):
    monkeypatch.setattr(llm_module, "_CLIENT_CACHE", ClientCache(capacity=2))
    invoke(llm, prompt_messages)
    invoke(llm, prompt_messages, openai_api_key="second-key")
    invoke(llm, prompt_messages)
    invoke(llm, prompt_messages, openai_api_key="third-key")
    first, second, third = clients[0]
    assert not first.is_closed()
    assert second.is_closed()
    assert not third.is_closed()


def test_unstarted_stream_does_not_acquire_client(llm, prompt_messages, clients):
    source = stream(llm, prompt_messages)
    source.close()
    assert not clients[0]


@pytest.mark.parametrize(
    "variable", ["OPENAI_ORG_ID", "OPENAI_PROJECT_ID", "OPENAI_BASE_URL"]
)
def test_environment_defaults_are_part_of_identity(
    llm, prompt_messages, clients, monkeypatch, variable
):
    first = "https://first.test/v1" if variable == "OPENAI_BASE_URL" else "first"
    second = "https://second.test/v1" if variable == "OPENAI_BASE_URL" else "second"
    monkeypatch.setenv(variable, first)
    invoke(llm, prompt_messages)
    monkeypatch.setenv(variable, second)
    invoke(llm, prompt_messages)
    assert len(clients[0]) == 2


def test_concurrent_invocations_share_client(llm, prompt_messages, clients):
    tasks = [gevent.spawn(invoke, llm, prompt_messages) for _ in range(8)]
    gevent.joinall(tasks, timeout=5, raise_error=True)
    assert all(task.ready() and task.value.message.content == "hello" for task in tasks)
    assert len(clients[0]) == 1
    assert len(clients[1]) == 8
