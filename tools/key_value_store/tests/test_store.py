from types import SimpleNamespace

import pytest
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin.errors.model import InvokeError

from tools.delete_value import DeleteValueTool
from tools.get_value import GetValueTool
from tools.set_value import SetValueTool


class Storage(dict):
    """As Dify's: bytes by name, and an error for a name it does not have."""

    def get(self, key):
        return self[key]

    def set(self, key, value):
        self[key] = value

    def exist(self, key):
        return key in self

    def delete(self, key):
        del self[key]


@pytest.fixture
def run():
    storage = Storage()

    def call(tool_class, **parameters):
        tool = tool_class.__new__(tool_class)
        tool.response_type = ToolInvokeMessage
        tool.session = SimpleNamespace(storage=storage)
        _, *variables = tool._invoke({"key": "app/1", **parameters})
        return {v.message.variable_name: v.message.variable_value for v in variables}

    call.storage = storage
    return call


def test_value_is_remembered(run):
    assert run(GetValueTool) == {"found": False, "value": ""}
    assert run(SetValueTool, value="一") == {"written": True, "found": False, "previous": ""}
    assert run(GetValueTool) == {"found": True, "value": "一"}
    assert run(SetValueTool, value="2") == {"written": True, "found": True, "previous": "一"}
    assert run(GetValueTool, key="app/2") == {"found": False, "value": ""}
    assert run(DeleteValueTool) == {"deleted": True}
    assert run(DeleteValueTool) == {"deleted": False}
    assert run(GetValueTool) == {"found": False, "value": ""}


def test_only_if_absent_keeps_the_first(run):
    assert run(SetValueTool, value="1", only_if_absent=True)["written"] is True
    assert run(SetValueTool, value="2", only_if_absent=True) == {"written": False, "found": True, "previous": "1"}
    assert run(GetValueTool)["value"] == "1"


def test_empty_value_is_not_a_missing_one(run):
    run(SetValueTool)
    assert run(GetValueTool) == {"found": True, "value": ""}
    assert run(SetValueTool, value="1", only_if_absent=True)["written"] is False


@pytest.mark.parametrize("key", ["../a b", "键", "x" * 512])
def test_any_key_fits(run, key):
    run(SetValueTool, key=key, value="1")
    assert run(GetValueTool, key=key)["value"] == "1"
    assert [len(name) for name in run.storage] == [64]


@pytest.mark.parametrize(
    ("parameters", "error"),
    [({"key": " "}, "Please input key"), ({"key": "x" * 513}, "too long"), ({"value": "é" * 600_000}, "too large")],
)
def test_refused(run, parameters, error):
    with pytest.raises(InvokeError, match=error):
        run(SetValueTool, **parameters)
    assert not run.storage
