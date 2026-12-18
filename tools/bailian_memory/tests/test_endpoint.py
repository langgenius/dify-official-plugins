"""In-process tests for Bailian Memory endpoint selection (pytest-shaped).

Fails before this change: every request went through a module-level BASE_URL
hardcoding dashscope.aliyuncs.com, so region-locked keys from the
International (Singapore) Model Studio console could never authorize."""

from __future__ import annotations

import dify_plugin  # noqa: F401  (gevent-patches ssl; must precede requests)

import ast
import sys
from pathlib import Path
from types import SimpleNamespace

_HERE = Path(__file__).resolve().parent
_PLUGIN_ROOT = _HERE.parent
sys.path.insert(0, str(_PLUGIN_ROOT))

from tools.base import BailianMemoryBaseTool  # noqa: E402


def _tool_with(credentials):
    t = BailianMemoryBaseTool()
    t.runtime = SimpleNamespace(credentials=credentials)
    return t


def test_default_is_byte_identical_cn():
    for creds in ({"dashscope_api_key": "x"},
                  {"dashscope_api_key": "x", "use_international_endpoint": "false"},
                  {"dashscope_api_key": "x", "use_international_endpoint": ""}):
        assert (_tool_with(creds)._get_base_url()
                == "https://dashscope.aliyuncs.com/api/v2/apps/memory")


def test_international_opt_in():
    t = _tool_with({"dashscope_api_key": "x", "use_international_endpoint": "true"})
    assert t._get_base_url() == "https://dashscope-intl.aliyuncs.com/api/v2/apps/memory"


def test_no_hardcoded_full_url_left():
    # the only allowed dashscope literals are the two bases + path constant in
    # base.py; no other file may carry a full dashscope URL
    for py in _PLUGIN_ROOT.rglob("*.py"):
        if "tests" in py.parts:
            continue
        tree = ast.parse(py.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                    and "dashscope" in node.value and "aliyuncs.com" in node.value:
                assert py.name == "base.py", (
                    f"dashscope URL outside base.py: {py.name}:{node.lineno}")


def test_validation_401_names_the_endpoint_it_hit(monkeypatch):
    """Exercise both region URLs without requiring a live DashScope response."""
    import pytest
    import requests

    requested = []

    def unauthorized(session, request, **kwargs):
        requested.append(request.url)
        response = requests.Response()
        response.status_code = 401
        response._content = b'{"code": "InvalidApiKey"}'
        return response

    monkeypatch.setattr(requests.Session, "send", unauthorized)

    from dify_plugin.errors.tool import ToolProviderCredentialValidationError
    from provider.bailian_memory import BailianMemoryProvider

    provider = BailianMemoryProvider.__new__(BailianMemoryProvider)
    for flag, host in (
        ("true", "dashscope-intl.aliyuncs.com"),
        ("false", "dashscope.aliyuncs.com"),
    ):
        credentials = {
            "dashscope_api_key": "sk-invalid-on-purpose",
            "use_international_endpoint": flag,
        }
        with pytest.raises(ToolProviderCredentialValidationError) as excinfo:
            provider._validate_credentials(credentials)
        assert requested.pop() == f"https://{host}/api/v2/apps/memory/memory_nodes/search"
        assert host in str(excinfo.value), (
            f"validation error must name {host}: {excinfo.value}"
        )
