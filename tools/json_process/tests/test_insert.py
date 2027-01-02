import json
import runpy
from pathlib import Path

import pytest
from dify_plugin.entities.tool import ToolRuntime


@pytest.fixture
def insert_tool():
    source = Path(__file__).resolve().parents[1] / "tools" / "insert.py"
    tool_class = runpy.run_path(str(source))["JSONParseTool"]
    return tool_class(
        runtime=ToolRuntime(credentials={}, user_id="test", session_id="test"), session=None
    )


@pytest.mark.parametrize(
    "create_path,expected",
    [
        ("False", {"keep": 1}),
        (False, {"keep": 1}),
        ("True", {"keep": 1, "new": "value"}),
        (True, {"keep": 1, "new": "value"}),
    ],
)
def test_insert_respects_create_path_selection(insert_tool, create_path, expected):
    messages = list(
        insert_tool.invoke(
            {
                "content": '{"keep": 1}',
                "query": "$.new",
                "new_value": "value",
                "create_path": create_path,
            }
        )
    )
    assert len(messages) == 1
    assert json.loads(messages[0].message.text) == expected


@pytest.mark.parametrize(
    "source,query,expected",
    [
        ({}, "$['tenant.id']", {"tenant.id": [1, 2]}),
        ({"a.b": {"keep": 1}}, "$['a.b']['x[0]']", {"a.b": {"keep": 1, "x[0]": [1, 2]}}),
        ([{"keep": 1}], "$[1].value", [{"keep": 1}, {"value": [1, 2]}]),
        ({}, "$.rows[1][0]", {"rows": [{}, [[1, 2]]]}),
        ({"items": [{}]}, "$.items[-1]['a.b']", {"items": [{"a.b": [1, 2]}]}),
    ],
)
def test_create_missing_jsonpath(insert_tool, source, query, expected):
    messages = list(
        insert_tool.invoke(
            {
                "content": json.dumps(source),
                "query": query,
                "new_value": "[1, 2]",
                "value_decode": True,
                "create_path": "True",
            }
        )
    )
    assert len(messages) == 1
    assert json.loads(messages[0].message.text) == expected


@pytest.mark.parametrize("query", ["$..id", "$.items[*].id", "$['a','b']"])
def test_insert_does_not_invent_a_key_for_unmatched_selectors(insert_tool, query):
    messages = list(
        insert_tool.invoke(
            {"content": "{}", "query": query, "new_value": "value", "create_path": True}
        )
    )
    assert len(messages) == 1
    assert "Cannot create a path" in messages[0].message.text
