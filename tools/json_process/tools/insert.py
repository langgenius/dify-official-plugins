import json
from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from jsonpath_ng import parse
from jsonpath_ng.jsonpath import Child, Fields, Index, JSONPath, Root


def _ensure_path(data: Any, path: JSONPath, default: Any) -> Any:
    """Return the value at a concrete JSONPath, creating only missing steps."""
    if isinstance(path, Root):
        return data
    if isinstance(path, Child):
        parent = _ensure_path(data, path.left, [] if isinstance(path.right, Index) else {})
        return _ensure_path(parent, path.right, default)
    if isinstance(path, Fields) and len(path.fields) == 1 and isinstance(data, dict):
        return data.setdefault(path.fields[0], default)
    if isinstance(path, Index) and len(path.indices) == 1 and isinstance(data, list):
        index = path.indices[0]
        while len(data) < index:
            data.append({})
        if index == len(data):
            data.append(default)
        return data[index]
    raise ValueError("Cannot create a path without a single object key or array index")


class JSONParseTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        """
        invoke tools
        """
        content = tool_parameters.get("content", "")
        if not content:
            yield self.create_text_message("Invalid parameter content")
            return
        query = tool_parameters.get("query", "")
        if not query:
            yield self.create_text_message("Invalid parameter query")
            return
        new_value = tool_parameters.get("new_value", "")
        if not new_value:
            yield self.create_text_message("Invalid parameter new_value")
            return
        index = tool_parameters.get("index")
        create_path_value = tool_parameters.get("create_path", False)
        create_path = create_path_value is True or create_path_value == "True"
        value_decode = tool_parameters.get("value_decode", False)
        ensure_ascii = tool_parameters.get("ensure_ascii", True)
        try:
            result = self._insert(
                content, query, new_value, ensure_ascii, value_decode, index, create_path
            )
            yield self.create_text_message(str(result))
        except Exception:
            yield self.create_text_message("Failed to insert JSON content")

    def _insert(
        self,
        origin_json,
        query,
        new_value,
        ensure_ascii: bool,
        value_decode: bool,
        index=None,
        create_path=False,
    ):
        try:
            input_data = json.loads(origin_json)
            expr = parse(query)
            if value_decode is True:
                try:
                    new_value = json.loads(new_value)
                except json.JSONDecodeError:
                    return "Cannot decode new value to json object"
            matches = expr.find(input_data)
            if not matches and create_path:
                _ensure_path(input_data, expr, new_value)
            else:
                for match in matches:
                    if isinstance(match.value, dict):
                        if isinstance(new_value, dict):
                            match.value.update(new_value)
                        else:
                            raise ValueError("Cannot insert non-dict value into dict")
                    elif isinstance(match.value, list):
                        if index is None:
                            match.value.append(new_value)
                        else:
                            match.value.insert(int(index), new_value)
                    else:
                        input_data = match.full_path.update(input_data, new_value)
            return json.dumps(input_data, ensure_ascii=ensure_ascii)
        except Exception as e:
            return str(e)
