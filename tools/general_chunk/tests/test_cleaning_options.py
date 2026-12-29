from unittest.mock import Mock

import pytest
from dify_plugin.core.runtime import Session
from dify_plugin.entities.tool import ToolRuntime

from tools.general import GeneralChunkTool


def chunk(text, **options):
    tool = GeneralChunkTool(
        runtime=ToolRuntime(credentials={}, user_id=None, session_id=None),
        session=Mock(spec=Session),
    )
    (result,) = tool.invoke(
        {
            "input_variable": text,
            "delimiter": "\n\n",
            "max_chunk_length": 1000,
            "chunk_overlap_length": 0,
            **options,
        }
    )
    return result.message.variable_value


@pytest.mark.parametrize(
    "spaces,links,expected",
    [
        (False, False, "one   two https://example.org user@example.org three"),
        (True, False, "one two https://example.org user@example.org three"),
        (False, True, "one   two   three"),
        (True, True, "one two three"),
    ],
)
def test_cleaning_options(spaces, links, expected):
    assert chunk(
        "one   two https://example.org user@example.org three",
        replace_consecutive_spaces_newlines_tabs=spaces,
        delete_all_urls_and_email_addresses=links,
    ) == [expected]


@pytest.mark.parametrize("value", [None, "false", "true", 1])
def test_only_boolean_true_enables_cleaning(value):
    text = "a\t\tb https://example.org user@example.org"
    assert chunk(text) == [text]
    assert chunk(
        text,
        replace_consecutive_spaces_newlines_tabs=value,
        delete_all_urls_and_email_addresses=value,
    ) == [text]


@pytest.mark.parametrize(
    "text,delimiter,expected",
    [
        ("A https://example.org. B", ". ", ["A ", "B"]),
        ("A user@example.org. B", ". ", ["A ", "B"]),
        ("A user@example.org. B https://dify.ai.", ".", ["A ", " B "]),
        ("Link:https://dify.ai/a", ":", ["Link"]),
        ("A https://example.org,B", ",", ["A ", "B"]),
        ("A https://example.org。B", "。", ["A ", "B"]),
        ("访问https://example.org/docs查看详情", "。", ["访问查看详情"]),
        ("官网：https://example.org/请在明天前注册。", "\n\n", ["官网：请在明天前注册。"]),
        ("访问https://example.org/查看详情。", "。", ["访问查看详情"]),
        ("参见 https://例子.测试。", "。", ["参见 "]),
        ("See https://zh.wikipedia.org/wiki/自然语言处理 here", "|", ["See  here"]),
        ("https://example.org###Next section", "###", ["Next section"]),
        ("first https://example.org###last", r"\u0023##", ["first ", "last"]),
        ("联系contact@naïve.fr或naïve@example.org。", "|", ["联系或。"]),
        ("See https://example.org/wiki/Python_(language).", "|", ["See ."]),
        ("文档 https://例子.测试/中文?token=abc。", "|", ["文档 。"]),
        ("文档 https://example.org/报告.pdf?key=abc。", "|", ["文档 。"]),
        ("See http://[::1]/#!/items?ids[]=123.", "|", ["See ."]),
        ("HTTPS://EXAMPLE.ORG http://user@host.com/path contact@example.org", "|", []),
    ],
)
def test_remove_plain_urls_and_emails(text, delimiter, expected):
    assert chunk(text, delimiter=delimiter, delete_all_urls_and_email_addresses=True) == expected


@pytest.mark.parametrize(
    "markdown",
    [
        "![map](https://cdn.example/avatar?user=a@b.com)",
        '![titled](https://cdn.example/map.png "Map")',
        "![single](HTTPS://cdn.example/icon.png 'Icon')",
        "![local](a.png)",
        "[text](https://example.org)",
        "[https://ngrok.com](https://ngrok.com)",
        "[john@test.com](mailto:john@test.com)",
        "![图 [1]](https://example.org/preview?sign=abc)",
        "[![Logo](https://example.org/logo.png)](https://example.org)",
    ],
)
def test_keep_markdown_next_to_plain_urls(markdown):
    assert chunk(
        f"See https://example.org{markdown} user@example.org",
        delete_all_urls_and_email_addresses=True,
    ) == [f"See {markdown} "]


@pytest.mark.parametrize(
    "text,delimiter,expected",
    [
        ("alpha\t\tbeta\u3000\u3000gamma\n\n\n\ndelta", "。", ["alpha beta gamma\n\ndelta"]),
        ("first\r\n\r\n\r\nsecond", "\r\n\r\n", ["first", "second"]),
        ("first \r\nsecond", "\r\n", ["first ", "second"]),
        ("first\n\n\r\nsecond", "\n\n", ["first", "second"]),
        ("first\n\r\n\r\nsecond", "\r\n\r\n", ["first", "second"]),
        ("first\n\n\nsecond", "\n\n\n", ["first\n\nsecond"]),
    ],
)
def test_whitespace_cleaning(text, delimiter, expected):
    assert (
        chunk(text, delimiter=delimiter, replace_consecutive_spaces_newlines_tabs=True) == expected
    )


def test_clean_before_length_based_splitting():
    text = "alpha https://example.org/very/long/path/that/exceeds/chunk/size beta"
    assert len(chunk(text, max_chunk_length=20)) > 1
    assert chunk(
        text,
        max_chunk_length=20,
        replace_consecutive_spaces_newlines_tabs=True,
        delete_all_urls_and_email_addresses=True,
    ) == ["alpha beta"]


def test_normalize_empty_lines_left_by_removed_urls():
    assert chunk(
        "a\n\nhttps://example.org\n\nb",
        delimiter="|",
        replace_consecutive_spaces_newlines_tabs=True,
        delete_all_urls_and_email_addresses=True,
    ) == ["a\n\nb"]
