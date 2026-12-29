import json

import pytest
from dify_plugin import Tool
from dify_plugin.entities.tool import ToolRuntime

from tools.delete import JSONDeleteTool
from tools.insert import JSONParseTool as JSONInsertTool
from tools.parse import JSONParseTool
from tools.replace import JSONReplaceTool


def invoke(tool_class: type[Tool], **parameters) -> str:
    tool = tool_class(
        runtime=ToolRuntime(credentials={}, user_id="test", session_id="test"),
        session=None,
    )
    (message,) = tool.invoke(parameters)
    return message.message.text


@pytest.mark.parametrize(
    "tool_class,parameters,invalid",
    [
        (JSONParseTool, {"content": "", "json_filter": "$"}, "content"),
        (JSONParseTool, {"content": "{}", "json_filter": ""}, "json_filter"),
        (JSONInsertTool, {"content": "", "query": "$", "new_value": "x"}, "content"),
        (JSONInsertTool, {"content": "{}", "query": "", "new_value": "x"}, "query"),
        (JSONInsertTool, {"content": "{}", "query": "$", "new_value": ""}, "new_value"),
        (JSONDeleteTool, {"content": "", "query": "$.a"}, "content"),
        (JSONDeleteTool, {"content": "{}", "query": ""}, "query"),
        (JSONReplaceTool, {}, "content"),
        (JSONReplaceTool, {"content": "{}"}, "query"),
        (JSONReplaceTool, {"content": "{}", "query": "$"}, "replace_value"),
        (JSONReplaceTool, {"content": "{}", "query": "$", "replace_value": "x"}, "replace_model"),
        (
            JSONReplaceTool,
            {"content": '"old"', "query": "$", "replace_value": "x", "replace_model": "pattern"},
            "replace_pattern",
        ),
    ],
)
def test_invalid_input_returns_only_the_first_error(tool_class, parameters, invalid):
    assert invoke(tool_class, **parameters) == f"Invalid parameter {invalid}"


def test_parse_extracts_matching_value():
    assert invoke(JSONParseTool, content='{"a": 1}', json_filter="$.a") == "1"


def test_replace_accepts_an_empty_replacement():
    result = invoke(
        JSONReplaceTool, content='{"a": "old"}', query="$.a", replace_model="value", replace_value=""
    )
    assert json.loads(result) == {"a": ""}
