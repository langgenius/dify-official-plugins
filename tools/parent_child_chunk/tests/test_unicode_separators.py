from unittest.mock import Mock

import pytest
from dify_plugin.core.runtime import Session
from dify_plugin.entities.tool import ToolRuntime

from tools.parent_child_chunk import ParentChildChunkTool


@pytest.fixture(
    params=[
        pytest.param(("。", "。"), id="chinese-period"),
        pytest.param(("😀", "😀"), id="emoji"),
        pytest.param(("|", "|"), id="ascii"),
        pytest.param((r"\n", "\n"), id="escaped-newline"),
        pytest.param((r"\u3002", "。"), id="escaped-codepoint"),
        pytest.param((r"。\n", "。\n"), id="unicode-and-escape"),
        pytest.param((r"\x", r"\x"), id="malformed-hex-escape"),
        pytest.param((r"\u12", r"\u12"), id="malformed-unicode-escape"),
        pytest.param((r"\N{invalid}", r"\N{invalid}"), id="malformed-named-escape"),
        pytest.param(("\\", "\\"), id="trailing-backslash"),
    ]
)
def separator_case(request):
    return request.param


def invoke_chunker(text, **options):
    tool = ParentChildChunkTool(
        runtime=ToolRuntime(credentials={}, user_id=None, session_id=None),
        session=Mock(spec=Session),
    )
    (result,) = tool.invoke({"input_text": text, **options})
    return result.message.variable_value.parent_child_chunks


def test_parent_separator(separator_case):
    configured, literal = separator_case
    text = f"第一段 Alpha{literal}Beta 第二段"

    chunks = invoke_chunker(text, separator=configured, subchunk_separator="~")

    assert [chunk.parent_content for chunk in chunks] == ["第一段 Alpha", "Beta 第二段"]
    assert [chunk.child_contents for chunk in chunks] == [
        ["第一段 Alpha"],
        ["Beta 第二段"],
    ]


@pytest.mark.parametrize("parent_mode", ["paragraph", "full_doc"])
def test_child_separator(separator_case, parent_mode):
    configured, literal = separator_case
    text = f"第一段 Alpha{literal}Beta 第二段"

    (parent,) = invoke_chunker(
        text, parent_mode=parent_mode, separator="~", subchunk_separator=configured
    )

    assert parent.parent_content == text
    assert parent.child_contents == ["第一段 Alpha", "Beta 第二段"]


@pytest.mark.parametrize(
    "text,expected",
    [
        ("naïve\n¿Cuánto?\n¾ cup", ["naïve", "¿Cuánto?", "¾ cup"]),
        ("¾", ["¾"]),
        ("a\x00b\x7fc\ufffed", ["abcd"]),
    ],
)
def test_paragraph_cleaning_before_child_split(text, expected):
    (parent,) = invoke_chunker(text)

    assert parent.parent_content == "\n".join(expected)
    assert parent.child_contents == expected


def test_character_split_preserves_child_separator_at_parent_limit():
    chunks = invoke_chunker("菜谱\n¾杯", max_length=4)

    assert [(c.parent_content, c.child_contents) for c in chunks] == [
        ("菜谱\n¾", ["菜谱", "¾"]),
        ("杯", ["杯"]),
    ]


@pytest.mark.parametrize("remove_emails", [False, True])
@pytest.mark.parametrize(
    "text,cleaned",
    [
        ("联系contact@naïve.fr或naïve@example.org。", "联系或。"),
        ("¿user@example.org? ¾ cup", "¿? ¾ cup"),
        ("联系platform9¾@example.org或a¿@example.org。", "联系或。"),
    ],
)
def test_latin1_email_cleanup_preserves_surrounding_text(text, cleaned, remove_emails):
    (parent,) = invoke_chunker(text, remove_urls_emails=remove_emails)

    expected = cleaned if remove_emails else text
    assert parent.parent_content == expected
    assert parent.child_contents == [expected]


def test_email_cleanup_also_removes_addresses_in_image_urls():
    image = "![image](https://cdn.example.org/naïve.png?email=jane@example.org)"
    (parent,) = invoke_chunker(image, remove_urls_emails=True)

    expected = "![image](https://cdn.example.org/naïve.png?email=)"
    assert parent.parent_content == expected
    assert parent.child_contents == [expected]
