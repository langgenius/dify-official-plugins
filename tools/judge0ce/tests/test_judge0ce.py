"""In-process tests for tools/judge0ce (pytest-shaped)."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_HERE = Path(__file__).resolve().parent
_PLUGIN_ROOT = _HERE.parent
sys.path.insert(0, str(_PLUGIN_ROOT))


def _ensure_stub_modules() -> None:
    if "requests" not in sys.modules:
        requests_stub = types.ModuleType("requests")
        requests_stub.exceptions = types.SimpleNamespace(
            RequestException=type("RequestException", (Exception,), {})
        )
        requests_stub.get = lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("requests.get must be patched")
        )
        sys.modules["requests"] = requests_stub

    if "httpx" not in sys.modules:
        httpx_stub = types.ModuleType("httpx")

        class _Resp:
            status_code = 201

            def json(self):
                return {"token": "abc123"}

        httpx_stub.post = lambda *a, **k: _Resp()
        sys.modules["httpx"] = httpx_stub

    if "dify_plugin" not in sys.modules:
        dify_plugin_stub = types.ModuleType("dify_plugin")

        class _BaseTool:
            def create_text_message(self, text):
                return ("text", text)

        dify_plugin_stub.Tool = _BaseTool
        entities = types.ModuleType("dify_plugin.entities")
        tool_mod = types.ModuleType("dify_plugin.entities.tool")
        tool_mod.ToolInvokeMessage = type("ToolInvokeMessage", (), {})
        entities.tool = tool_mod
        sys.modules["dify_plugin"] = dify_plugin_stub
        sys.modules["dify_plugin.entities"] = entities
        sys.modules["dify_plugin.entities.tool"] = tool_mod


_ensure_stub_modules()
for _name in list(sys.modules):
    if _name.startswith("executeCode") or _name.startswith("judge0ce"):
        sys.modules.pop(_name, None)

from importlib import util as _importlib_util  # noqa: E402

spec = _importlib_util.spec_from_file_location(
    "executeCode", _PLUGIN_ROOT / "tools" / "executeCode.py"
)
executeCode = _importlib_util.module_from_spec(spec)
sys.modules[spec.name] = executeCode
spec.loader.exec_module(executeCode)


class _PollResponse:
    status_code = 200

    def json(self):
        return {
            "stdout": "hi",
            "stderr": "",
            "compile_output": "",
            "message": "",
            "status": {"description": "Accepted"},
            "time": "0.01",
            "memory": "1024",
        }


def _make_tool(credentials):
    tool = object.__new__(executeCode.ExecuteCodeTool)
    tool.runtime = SimpleNamespace(credentials=credentials)
    tool.create_text_message = lambda text: ("text", text)
    return tool


def _params():
    return {"language_id": 71, "source_code": "print('hi')", "stdin": ""}


def test_judge0ce_missing_api_key_no_http():
    tool = _make_tool({})
    fake_get = mock.Mock(side_effect=AssertionError("no http"))
    with mock.patch.object(executeCode.requests, "get", fake_get):
        msgs = list(tool._invoke(_params()))
    assert msgs[0][1] == "Judge0 CE RapidAPI key is required."
    assert fake_get.call_count == 0


def test_judge0ce_requests_get_uses_timeout():
    tool = _make_tool({"X-RapidAPI-Key": "secret"})
    fake_get = mock.Mock(return_value=_PollResponse())

    class _SubmitResp:
        status_code = 201

        def json(self):
            return {"token": "abc123"}

    with mock.patch.object(executeCode, "post", return_value=_SubmitResp()):
        with mock.patch.object(executeCode.requests, "get", fake_get):
            list(tool._invoke(_params()))
    assert fake_get.call_args.kwargs.get("timeout") == 10


def test_judge0ce_happy_path():
    tool = _make_tool({"X-RapidAPI-Key": "secret"})
    fake_get = mock.Mock(return_value=_PollResponse())

    class _SubmitResp:
        status_code = 201

        def json(self):
            return {"token": "abc123"}

    with mock.patch.object(executeCode, "post", return_value=_SubmitResp()):
        with mock.patch.object(executeCode.requests, "get", fake_get):
            msgs = list(tool._invoke(_params()))
    assert any(m[0] == "text" and "stdout: hi" in m[1] for m in msgs)


class _SubmitResponse:
    status_code = 201

    def json(self):
        return {"token": "abc123"}


class _StatusResponse:
    status_code = 200

    def __init__(self, status_id, description, stdout=None):
        self._body = {
            "stdout": stdout,
            "stderr": None,
            "compile_output": None,
            "message": None,
            "status": {"id": status_id, "description": description},
            "time": "0.01",
            "memory": 1024,
        }

    def json(self):
        return self._body


def test_judge0ce_default_is_rapidapi():
    tool = _make_tool({"X-RapidAPI-Key": "secret"})
    fake_post = mock.Mock(return_value=_SubmitResponse())
    fake_get = mock.Mock(return_value=_PollResponse())
    with mock.patch.object(executeCode, "post", fake_post):
        with mock.patch.object(executeCode.requests, "get", fake_get):
            list(tool._invoke(_params()))
    assert fake_post.call_args.args[0] == "https://judge0-ce.p.rapidapi.com/submissions"
    assert fake_post.call_args.kwargs["headers"]["X-RapidAPI-Host"] == "judge0-ce.p.rapidapi.com"
    assert fake_get.call_args.args[0] == "https://judge0-ce.p.rapidapi.com/submissions/abc123"


def test_judge0ce_self_hosted_base_url_sends_the_key_as_x_auth_token():
    tool = _make_tool({"X-RapidAPI-Key": "secret", "base_url": " https://judge0.example.com/ "})
    fake_post = mock.Mock(return_value=_SubmitResponse())
    fake_get = mock.Mock(return_value=_PollResponse())
    with mock.patch.object(executeCode, "post", fake_post):
        with mock.patch.object(executeCode.requests, "get", fake_get):
            msgs = list(tool._invoke(_params()))
    assert fake_post.call_args.args[0] == "https://judge0.example.com/submissions"
    headers = fake_post.call_args.kwargs["headers"]
    assert headers["X-Auth-Token"] == "secret"
    assert "X-RapidAPI-Host" not in headers and "X-RapidAPI-Key" not in headers
    assert fake_get.call_args.args[0] == "https://judge0.example.com/submissions/abc123"
    assert fake_get.call_args.kwargs["headers"]["X-Auth-Token"] == "secret"
    assert any("stdout: hi" in m[1] for m in msgs)


def test_judge0ce_self_hosted_without_a_key_sends_no_auth_header():
    tool = _make_tool({"base_url": "http://localhost:2358"})
    fake_post = mock.Mock(return_value=_SubmitResponse())
    fake_get = mock.Mock(return_value=_PollResponse())
    with mock.patch.object(executeCode, "post", fake_post):
        with mock.patch.object(executeCode.requests, "get", fake_get):
            msgs = list(tool._invoke(_params()))
    assert fake_post.call_args.args[0] == "http://localhost:2358/submissions"
    assert "X-Auth-Token" not in fake_post.call_args.kwargs["headers"]
    assert any("stdout: hi" in m[1] for m in msgs)


def test_judge0ce_base_url_without_a_scheme_is_refused():
    tool = _make_tool({"X-RapidAPI-Key": "secret", "base_url": "judge0.example.com"})
    fake_post = mock.Mock(side_effect=AssertionError("no http"))
    with mock.patch.object(executeCode, "post", fake_post):
        msgs = list(tool._invoke(_params()))
    assert "http:// or https://" in msgs[0][1]
    assert fake_post.call_count == 0


def test_judge0ce_waits_while_the_submission_is_queued_or_processing():
    tool = _make_tool({"X-RapidAPI-Key": "secret"})
    fake_get = mock.Mock(
        side_effect=[
            _StatusResponse(1, "In Queue"),
            _StatusResponse(2, "Processing"),
            _StatusResponse(3, "Accepted", stdout="hi"),
        ]
    )
    with mock.patch.object(executeCode, "post", return_value=_SubmitResponse()):
        with mock.patch.object(executeCode.requests, "get", fake_get):
            with mock.patch.object(executeCode.time, "sleep") as sleep:
                msgs = list(tool._invoke(_params()))
    assert fake_get.call_count == 3
    assert sleep.call_count == 2
    assert any("stdout: hi" in m[1] and "status: Accepted" in m[1] for m in msgs)


def test_judge0ce_stops_waiting_after_the_deadline():
    tool = _make_tool({"X-RapidAPI-Key": "secret"})
    fake_get = mock.Mock(return_value=_StatusResponse(1, "In Queue"))
    clock = iter([0.0, 30.0, 61.0])
    with mock.patch.object(executeCode, "post", return_value=_SubmitResponse()):
        with mock.patch.object(executeCode.requests, "get", fake_get):
            with mock.patch.object(executeCode.time, "sleep"):
                with mock.patch.object(executeCode.time, "monotonic", side_effect=lambda: next(clock)):
                    msgs = list(tool._invoke(_params()))
    assert fake_get.call_count == 2
    assert "abc123" in msgs[-1][1] and "In Queue" in msgs[-1][1]


def test_judge0ce_sends_expected_output_and_files_only_when_given():
    # Judge0 compares the output with any expected_output it gets, an empty one too,
    # so sending "" marked every run that printed something as Wrong Answer.
    tool = _make_tool({"X-RapidAPI-Key": "secret"})
    fake_post = mock.Mock(return_value=_SubmitResponse())
    with mock.patch.object(executeCode, "post", fake_post):
        with mock.patch.object(executeCode.requests, "get", return_value=_PollResponse()):
            list(tool._invoke(_params()))
            sent = json.loads(fake_post.call_args.kwargs["data"])
            assert "expected_output" not in sent and "additional_files" not in sent
            list(tool._invoke({**_params(), "expected_output": "hi\n"}))
            sent = json.loads(fake_post.call_args.kwargs["data"])
            assert sent["expected_output"] == "hi\n"


def test_judge0ce_resource_units_and_zero_values():
    tool = _make_tool({"X-RapidAPI-Key": "secret"})
    for time, memory in (("0.01", 1024), (0, 0)):
        response = _StatusResponse(3, "Accepted", stdout="hi")
        response.json().update(time=time, memory=memory)
        with (
            mock.patch.object(executeCode, "post", return_value=_SubmitResponse()),
            mock.patch.object(executeCode.requests, "get", return_value=response),
        ):
            msgs = list(tool._invoke(_params()))
        assert msgs[0][1].endswith(f"time: {time} seconds\nmemory: {memory} KB")


def test_judge0ce_unavailable_metrics_have_no_units():
    tool = _make_tool({"X-RapidAPI-Key": "secret"})
    for metrics in ({"time": None, "memory": None}, {}):
        response = _StatusResponse(6, "Compilation Error")
        response.json().pop("time")
        response.json().pop("memory")
        response.json().update(metrics)
        with (
            mock.patch.object(executeCode, "post", return_value=_SubmitResponse()),
            mock.patch.object(executeCode.requests, "get", return_value=response),
        ):
            msgs = list(tool._invoke(_params()))
        assert msgs[0][1].endswith("time: N/A\nmemory: N/A")
