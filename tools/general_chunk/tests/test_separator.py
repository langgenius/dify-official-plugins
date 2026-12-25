from unittest.mock import Mock

import pytest
from dify_plugin.core.runtime import Session
from dify_plugin.entities.tool import ToolRuntime

from tools.general import GeneralChunkTool
from tools.splitter.fixed_text_splitter import FixedRecursiveCharacterTextSplitter


@pytest.mark.parametrize(
    "separator,text",
    [
        ("。", "first。second"),
        ("😀", "first😀second"),
        (r"\n", "first\nsecond"),
        (r"。\n", "first。\nsecond"),
        (r"\\", r"first\second"),
    ],
)
def test_fixed_separator_preserves_unicode_and_decodes_escapes(separator, text):
    splitter = FixedRecursiveCharacterTextSplitter(
        fixed_separator=separator,
        chunk_size=100,
        chunk_overlap=0,
    )
    assert splitter.split_text(text) == ["first", "second"]


@pytest.mark.parametrize(
    "separator,text",
    [
        ("\\", r"first\second"),
        ("end\\", r"firstend\second"),
        (r"\users", r"first\userssecond"),
        (r"\xml", r"first\xmlsecond"),
        (r"\U0001", r"first\U0001second"),
        (r"\N{bad", r"first\N{badsecond"),
    ],
)
def test_fixed_separator_falls_back_on_malformed_escape_sequences(separator, text):
    splitter = FixedRecursiveCharacterTextSplitter(
        fixed_separator=separator,
        chunk_size=100,
        chunk_overlap=0,
    )
    assert splitter.fixed_separator == separator
    assert splitter.split_text(text) == ["first", "second"]


@pytest.mark.parametrize(
    "delimiter,text",
    [
        ("\\", r"alpha\beta"),
        (r"\users", r"alpha\usersbeta"),
    ],
)
def test_general_chunk_tool_handles_malformed_escape_delimiter(delimiter, text):
    tool = GeneralChunkTool(
        runtime=ToolRuntime(credentials={}, user_id=None, session_id=None),
        session=Mock(spec=Session),
    )
    (result,) = tool.invoke(
        {
            "input_variable": text,
            "delimiter": delimiter,
            "max_chunk_length": 100,
            "chunk_overlap_length": 0,
        }
    )
    assert result.message.variable_value == ["alpha", "beta"]


@pytest.mark.parametrize(
    "separator,text,expected",
    [
        ("\n\n", "first\n\n\n\nsecond", ["first", "second"]),
        ("。", "。first。。second。", ["first", "second"]),
        ("\n\n", "first\n\n \n\nsecond", ["first", "second"]),
        ("\n\n", "\n\n\n\n", []),
    ],
)
def test_consecutive_separators_do_not_produce_empty_chunks(separator, text, expected):
    splitter = FixedRecursiveCharacterTextSplitter(
        fixed_separator=separator,
        chunk_size=100,
        chunk_overlap=0,
    )
    assert splitter.split_text(text) == expected
