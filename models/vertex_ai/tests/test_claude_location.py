from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from dify_plugin.errors.model import InvokeBadRequestError

from anthropic.types import Message, TextBlock, Usage
from dify_plugin.entities.model.message import UserPromptMessage

import models.llm.llm as llm_module
from models.llm.llm import VertexAiLargeLanguageModel


class _FakeMessages:
    def create(self, **kwargs):
        return Message(
            id="msg_test",
            type="message",
            role="assistant",
            model=kwargs["model"],
            content=[TextBlock(type="text", text="ok")],
            stop_reason="end_turn",
            stop_sequence=None,
            usage=Usage(input_tokens=1, output_tokens=1),
        )

    # Non-streaming calls go through messages.stream() and collect the final message.
    @contextmanager
    def stream(self, **kwargs):
        yield SimpleNamespace(get_final_message=lambda: self.create(**kwargs))


def _patch_client(monkeypatch) -> list[str]:
    regions: list[str] = []

    class FakeAnthropicVertex:
        def __init__(self, region, project_id, access_token=None):
            regions.append(region)
            self.messages = _FakeMessages()

    monkeypatch.setattr(llm_module, "AnthropicVertex", FakeAnthropicVertex)
    return regions


def _generate(credentials: dict, model: str = "claude-sonnet-4-6"):
    return VertexAiLargeLanguageModel([])._generate_anthropic(
        model,
        credentials,
        [UserPromptMessage(content="hi")],
        {"max_tokens": 16},
        stream=False,
    )


def test_claude_works_when_anthropic_location_is_omitted(monkeypatch):
    # Dify drops optional credential fields that are left blank, so the key is absent.
    regions = _patch_client(monkeypatch)
    result = _generate({"vertex_project_id": "proj", "vertex_location": "europe-west1"})
    assert result.message.content == "ok"
    assert regions == ["europe-west1"]


@pytest.mark.parametrize(
    "model",
    [
        "claude-opus-5",
        "claude-opus-5-5",
        "claude-opus-5-6",
        "claude-sonnet-5-5",
        "claude-sonnet-5-6",
        "claude-haiku-5-5",
        "claude-fable-5",
        "claude-fable-5-1",
        "claude-fable-5-2",
    ],
)
def test_new_claude_models_default_to_us(monkeypatch, model):
    # No location configured at all: the newer Claude generations are
    # online only on the us/eu multi-region and global endpoints
    # (us-east5 serves batch predictions only), so the default is
    # the US multi-region endpoint.
    regions = _patch_client(monkeypatch)
    _generate({"vertex_project_id": "proj"}, model=model)
    assert regions == ["us"]


@pytest.mark.parametrize(
    "credentials",
    [
        {"vertex_project_id": "proj", "vertex_location": "us-central1"},
        {"vertex_project_id": "proj", "vertex_location": "us-east5"},
        {
            "vertex_project_id": "proj",
            "vertex_location": "eu",
            "vertex_anthropic_location": "europe-west1",
        },
    ],
)
@pytest.mark.parametrize("model", ["claude-opus-5-6", "claude-fable-5-2", "claude-opus-4-8"])
def test_us_only_models_reject_unsupported_locations(monkeypatch, credentials, model):
    # Online availability is us/eu/global only: a single-region location
    # must fail closed with an explicit error, not a silent upstream 400.
    _patch_client(monkeypatch)
    with pytest.raises(InvokeBadRequestError, match="not served online from location"):
        _generate(credentials, model=model)


def test_us_only_models_accept_eu_and_global(monkeypatch):
    for location in ("eu", "global"):
        regions = _patch_client(monkeypatch)
        _generate({"vertex_project_id": "proj", "vertex_location": location}, model="claude-opus-5-6")
        assert regions == [location]


def test_legacy_models_still_accept_single_region_locations(monkeypatch):
    # Opus 4.6 / Sonnet 4.6 are online in us-east5, so the US-only
    # restriction does not apply to them. Legacy locations are passed
    # through unvalidated (documented in _generate_anthropic).
    regions = _patch_client(monkeypatch)
    _generate(
        {"vertex_project_id": "proj", "vertex_location": "us-east5"},
        model="claude-opus-4-6",
    )
    assert regions == ["us-east5"]


def test_claude_uses_anthropic_location_when_set(monkeypatch):
    regions = _patch_client(monkeypatch)
    _generate(
        {
            "vertex_project_id": "proj",
            "vertex_location": "europe-west1",
            "vertex_anthropic_location": "us-east5",
        }
    )
    assert regions == ["us-east5"]
