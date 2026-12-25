import json
from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage

from tools.jev_client import ask


def parse_state(value: Any) -> Any:
    """Text as it is, unless it is a JSON object or array: Dify renders those to text in a field."""
    if not isinstance(value, str):
        return value
    try:
        parsed = json.loads(value)
    except ValueError:
        return value
    return parsed if isinstance(parsed, dict | list) else value


def parse_questions(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError as e:
            raise ValueError(f"questions is not valid JSON: {e}") from e
    if not isinstance(value, dict) or not value:
        raise ValueError("questions must be a JSON object with one entry per question.")
    for name, question in value.items():
        if not isinstance(question, dict) or not isinstance(question.get("type"), str):
            raise ValueError(  # noqa: TRY004 - bad input, like the rest
                f"questions.{name} must be an object with a type, such as noul."
            )
    return value


class AskJevTool(Tool):
    """Failures are raised, so that the node fails and its retry and error branch work."""

    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        state = parse_state(tool_parameters.get("state"))
        if state in (None, "", {}, []):
            raise ValueError("state is empty.")
        questions = parse_questions(tool_parameters.get("questions"))
        model = str(tool_parameters.get("model") or "").strip() or "jev-latest"

        reply = ask(self.runtime.credentials, model, state, questions)
        result = {
            "answers": reply["answers"],
            "usage": reply.get("usage") or {},
            "model": reply.get("model") or model,
        }
        yield self.create_json_message(result)
        for name, value in result.items():
            yield self.create_variable_message(name, value)
