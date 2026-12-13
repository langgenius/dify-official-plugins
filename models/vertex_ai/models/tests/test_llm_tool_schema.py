import os
import sys

from dify_plugin.entities.model.message import PromptMessageTool
from google.genai import types

try:
    from models.llm.llm import VertexAiLargeLanguageModel
except ImportError:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
    from models.llm.llm import VertexAiLargeLanguageModel


def test_empty_tool_parameters_are_omitted():
    llm = VertexAiLargeLanguageModel([])
    tool = PromptMessageTool(
        name="ping",
        description="Ping an external service",
        parameters={"type": "object", "properties": {}},
    )

    genai_tool = llm._convert_tools_to_genai_tool([tool])

    declaration = genai_tool.function_declarations[0]
    assert isinstance(declaration, types.FunctionDeclaration)
    assert declaration.parameters is None
    assert declaration.parameters_json_schema is None


def test_tool_parameters_pass_through_as_native_json_schema():
    llm = VertexAiLargeLanguageModel([])
    parameters = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Search query"},
            "limit": {"type": "integer", "description": "Maximum results"},
            "mode": {"type": "select", "enum": ["fast", "full"]},
            "filters": {
                "type": "object",
                "properties": {
                    "archived": {"type": "boolean"},
                },
                "required": ["archived"],
            },
            "tags": {
                "type": "array",
                "items": {"type": "string"},
            },
            "note": {"type": "string", "nullable": True},
            "optional_count": {"type": ["integer", "null"]},
        },
        "required": ["query"],
    }
    tool = PromptMessageTool(name="search", description="Search documents", parameters=parameters)

    genai_tool = llm._convert_tools_to_genai_tool([tool])

    declaration = genai_tool.function_declarations[0]
    # Native JSON schema passthrough: parameter types survive verbatim
    # (the previous hand-rolled converter coerced everything to strings).
    assert declaration.parameters is None
    assert declaration.parameters_json_schema == parameters


def test_tool_parameters_without_type_are_passed_through_unchanged():
    llm = VertexAiLargeLanguageModel([])
    parameters = {
        "properties": {
            "filters": {
                "properties": {
                    "labels": {
                        "items": {"type": "string"},
                    },
                },
            },
        },
    }
    tool = PromptMessageTool(name="search", description="Search documents", parameters=parameters)

    genai_tool = llm._convert_tools_to_genai_tool([tool])

    declaration = genai_tool.function_declarations[0]
    assert declaration.parameters_json_schema == parameters
