import pytest
from dify_plugin.entities.tool import ToolRuntime

from tools.general import GeneralChunkTool


def _invoke_general_chunk(tool_parameters: dict) -> list[str]:
    tool = GeneralChunkTool(
        runtime=ToolRuntime(credentials={}, user_id=None, session_id=None), session=None
    )
    (result,) = tool.invoke(tool_parameters)
    return result.message.variable_value


@pytest.mark.parametrize(
    "replace_spaces,delete_urls_emails,expected",
    [
        (False, False, ["one   two https://example.org user@example.org three"]),
        (True, False, ["one two https://example.org user@example.org three"]),
        (False, True, ["one   two   three"]),
        (True, True, ["one two three"]),
    ],
)
def test_cleaning_options_combinations(replace_spaces, delete_urls_emails, expected):
    chunks = _invoke_general_chunk(
        {
            "input_variable": "one   two https://example.org user@example.org three",
            "delimiter": "\n\n",
            "max_chunk_length": 1000,
            "chunk_overlap_length": 0,
            "replace_consecutive_spaces_newlines_tabs": replace_spaces,
            "delete_all_urls_and_email_addresses": delete_urls_emails,
        }
    )
    assert chunks == expected


@pytest.mark.parametrize("flag_value", [None, "false", "true", 1])
def test_non_true_boolean_flags_do_not_enable_cleaning(flag_value):
    text = "one   two https://example.org user@example.org"
    chunks = _invoke_general_chunk(
        {
            "input_variable": text,
            "delimiter": "\n\n",
            "max_chunk_length": 1000,
            "chunk_overlap_length": 0,
            "replace_consecutive_spaces_newlines_tabs": flag_value,
            "delete_all_urls_and_email_addresses": flag_value,
        }
    )
    assert chunks == [text]


def test_omitted_cleaning_flags_preserve_original_text():
    text = "one   two\t\tthree\n\n\n\nhttps://example.org user@example.org"
    chunks = _invoke_general_chunk(
        {
            "input_variable": text,
            "delimiter": "。",
            "max_chunk_length": 1000,
            "chunk_overlap_length": 0,
        }
    )
    assert chunks == [text]


def test_delete_urls_and_emails_preserves_markdown_images_alt_text_and_titles():
    text = (
        "![map](https://cdn.example/avatar?user=a@b.com) "
        '![titled](https://cdn.example/map.png "Map") '
        "![single](HTTPS://cdn.example/icon.png 'Icon') "
        "![local](a.png) [text](https://example.org) "
        "HTTPS://EXAMPLE.COM/Path http://user@host.com/path contact@example.com"
    )
    chunks = _invoke_general_chunk(
        {
            "input_variable": text,
            "delimiter": "\n\n",
            "max_chunk_length": 1000,
            "chunk_overlap_length": 0,
            "replace_consecutive_spaces_newlines_tabs": True,
            "delete_all_urls_and_email_addresses": True,
        }
    )
    assert chunks == [
        "![map](https://cdn.example/avatar?user=a@b.com) "
        '![titled](https://cdn.example/map.png "Map") '
        "![single](HTTPS://cdn.example/icon.png 'Icon') "
        "![local](a.png) [text]() "
    ]


@pytest.mark.parametrize("text", ["A https://example.org. B", "A user@example.org. B"])
def test_delete_urls_and_emails_preserves_trailing_english_sentence_period(text):
    chunks = _invoke_general_chunk(
        {
            "input_variable": text,
            "delimiter": ". ",
            "max_chunk_length": 1000,
            "chunk_overlap_length": 0,
            "delete_all_urls_and_email_addresses": True,
        }
    )
    assert chunks == ["A ", "B"]


@pytest.mark.parametrize("replace_spaces", [False, True])
def test_delete_urls_does_not_swallow_following_chinese_delimiter_or_text(replace_spaces):
    chunks = _invoke_general_chunk(
        {
            "input_variable": "A https://example.org。B",
            "delimiter": "。",
            "max_chunk_length": 1000,
            "chunk_overlap_length": 0,
            "replace_consecutive_spaces_newlines_tabs": replace_spaces,
            "delete_all_urls_and_email_addresses": True,
        }
    )
    assert chunks == ["A ", "B"]


def test_delete_urls_stops_before_inline_chinese_text():
    chunks = _invoke_general_chunk(
        {
            "input_variable": "访问https://example.org/docs查看详情",
            "delimiter": "。",
            "max_chunk_length": 1000,
            "chunk_overlap_length": 0,
            "delete_all_urls_and_email_addresses": True,
        }
    )
    assert chunks == ["访问查看详情"]


def test_replace_consecutive_whitespace_newlines_tabs_and_unicode_spaces():
    chunks = _invoke_general_chunk(
        {
            "input_variable": "alpha\t\tbeta\u3000\u3000gamma\n\n\n\ndelta",
            "delimiter": "。",
            "max_chunk_length": 1000,
            "chunk_overlap_length": 0,
            "replace_consecutive_spaces_newlines_tabs": True,
        }
    )
    assert chunks == ["alpha beta gamma\n\ndelta"]


def test_replace_consecutive_whitespace_handles_crlf_without_breaking_delimiters():
    collapsed = _invoke_general_chunk(
        {
            "input_variable": "first\r\n\r\n\r\nsecond",
            "delimiter": "\r\n\r\n",
            "max_chunk_length": 1000,
            "chunk_overlap_length": 0,
            "replace_consecutive_spaces_newlines_tabs": True,
        }
    )
    preserved_crlf = _invoke_general_chunk(
        {
            "input_variable": "first \r\nsecond",
            "delimiter": "\r\n",
            "max_chunk_length": 1000,
            "chunk_overlap_length": 0,
            "replace_consecutive_spaces_newlines_tabs": True,
        }
    )
    assert collapsed == ["first", "second"]
    assert preserved_crlf == ["first ", "second"]


def test_whitespace_normalization_runs_before_splitting_custom_triple_newline_delimiter():
    chunks = _invoke_general_chunk(
        {
            "input_variable": "first\n\n\nsecond",
            "delimiter": "\n\n\n",
            "max_chunk_length": 1000,
            "chunk_overlap_length": 0,
            "replace_consecutive_spaces_newlines_tabs": True,
        }
    )
    assert chunks == ["first\n\nsecond"]


def test_cleaning_runs_before_length_based_splitting():
    text = "alpha https://example.org/very/long/path/that/exceeds/chunk/size beta"
    uncleaned = _invoke_general_chunk(
        {
            "input_variable": text,
            "delimiter": "\n\n",
            "max_chunk_length": 20,
            "chunk_overlap_length": 0,
            "replace_consecutive_spaces_newlines_tabs": False,
            "delete_all_urls_and_email_addresses": False,
        }
    )
    cleaned = _invoke_general_chunk(
        {
            "input_variable": text,
            "delimiter": "\n\n",
            "max_chunk_length": 20,
            "chunk_overlap_length": 0,
            "replace_consecutive_spaces_newlines_tabs": True,
            "delete_all_urls_and_email_addresses": True,
        }
    )
    assert len(uncleaned) > 1
    assert cleaned == ["alpha beta"]


def test_only_urls_and_emails_returns_empty_chunks():
    chunks = _invoke_general_chunk(
        {
            "input_variable": "https://example.org   user@example.org",
            "delimiter": "\n\n",
            "max_chunk_length": 1000,
            "chunk_overlap_length": 0,
            "replace_consecutive_spaces_newlines_tabs": True,
            "delete_all_urls_and_email_addresses": True,
        }
    )
    assert chunks == []
