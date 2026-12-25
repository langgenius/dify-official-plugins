from unittest.mock import Mock

import pytest
from dify_plugin.core.runtime import Session
from dify_plugin.entities.tool import ToolRuntime

from tools.general import GeneralChunkTool
from tools.splitter.fixed_text_splitter import FixedRecursiveCharacterTextSplitter


@pytest.fixture
def tool():
    return GeneralChunkTool(
        runtime=ToolRuntime(credentials={}, user_id=None, session_id=None),
        session=Mock(spec=Session),
    )


@pytest.mark.parametrize(
    ("text", "max_length", "overlap", "expected"),
    [
        pytest.param(
            "red fox blue jay", 10, 0, ["red fox", "blue jay"], id="recursive"
        ),
        pytest.param("red fox blue jay", 99, 0, ["red fox blue jay"], id="short"),
        pytest.param("red fox up now", 10, 0, ["red fox up", "now"], id="exact-fit"),
        pytest.param(
            "red fox blue jay", 10, 4, ["red fox", "fox blue", "blue jay"], id="overlap"
        ),
        pytest.param(
            "red fox blue jay",
            10,
            3,
            ["red fox", "fox blue", "jay"],
            id="overlap-one-word",
        ),
        pytest.param("a b c d e f", 5, 2, ["a b c", "c d e", "e f"], id="short-words"),
        pytest.param("a 😀 b 界 c", 5, 1, ["a 😀 b", "b 界 c"], id="unicode-overlap"),
        pytest.param("", 10, 0, [], id="empty-input"),
        pytest.param("A. B. Last", 5, 0, ["A. B", "Last"], id="sentence-boundaries"),
        pytest.param(
            "a\n\nb\n\nlast", 5, 0, ["a\n\nb", "last"], id="paragraph-boundaries"
        ),
        pytest.param(
            "red  fox\nblue\tjay",
            10,
            0,
            ["red fox", "blue jay"],
            id="recursive-whitespace",
        ),
        pytest.param(
            "red  fox\nblue\tjay", 99, 0, ["red  fox\nblue\tjay"], id="short-whitespace"
        ),
        pytest.param("红 fox 蓝 jay", 6, 0, ["红 fox", "蓝 jay"], id="unicode-words"),
        pytest.param(
            "red fox\n\nblue jay",
            10,
            0,
            ["red fox", "blue jay"],
            id="paragraph-fallback",
        ),
        pytest.param(
            "red fox|blue jay", 10, 0, ["red fox", "blue jay"], id="fixed-delimiter"
        ),
        pytest.param(
            "abcdefghijk", 5, 0, ["abcde", "fghij", "k"], id="character-fallback"
        ),
        pytest.param(
            "abcdefghij", 4, 2, ["abcd", "cdef", "efgh", "ghij"], id="half-overlap"
        ),
        pytest.param(
            "甲乙丙丁戊己庚",
            4,
            3,
            ["甲乙丙丁", "乙丙丁戊", "丙丁戊己", "丁戊己庚"],
            id="cjk-overlap",
        ),
        pytest.param(
            "abcdef", 4, 4, ["abcd", "bcde", "cdef"], id="full-overlap-makes-progress"
        ),
        pytest.param(
            "字😀ä1234|abcde",
            4.0,
            2.0,
            ["字😀ä1", "ä123", "234", "abcd", "cde"],
            id="short-tails-and-fixed-delimiter",
        ),
        pytest.param(
            "abc\ndefghi", 4, 2, ["abc\n", "c\nde", "defg", "fghi"], id="line-break"
        ),
        pytest.param(
            "A。abc\ndefghi。z",
            4,
            2,
            ["A", "abc\n", "c\nde", "defg", "fghi", "z"],
            id="recursive-line-break",
        ),
    ],
)
def test_general_chunk_word_boundaries(tool, text, max_length, overlap, expected):
    (result,) = tool.invoke(
        {
            "input_variable": text,
            "delimiter": "|",
            "max_chunk_length": max_length,
            "chunk_overlap_length": overlap,
        }
    )

    chunks = result.message.variable_value
    assert chunks == expected
    assert all(len(chunk) <= max_length for chunk in chunks)


@pytest.mark.parametrize(
    ("size", "options", "expected"),
    [
        (1, {}, ["a", "b"]),
        (4, {}, ["aaaa", "aab"]),
        (100, {"chunk_overlap_length": None}, ["a" * 100, "a" * 50 + "b"]),
        (101, {}, ["a" * 101, "a" * 50 + "b"]),
        (1000, {}, ["a" * 1000, "a" * 100 + "b"]),
        (1000, {"chunk_overlap_length": 0}, ["a" * 1000, "b"]),
    ],
)
def test_optional_overlap(tool, size, options, expected):
    text = "a" * size + "b"
    (result,) = tool.invoke(
        {"input_variable": text, "delimiter": "|", "max_chunk_length": size, **options}
    )
    assert result.message.variable_value == expected


@pytest.mark.parametrize(
    ("size", "overlap"), [(0, 0), (4, -1), (4, 5), (4.5, 2), (4, 1.5)]
)
def test_invalid_character_counts(tool, size, overlap):
    params = {
        "input_variable": "abcdefghij",
        "delimiter": "|",
        "max_chunk_length": size,
        "chunk_overlap_length": overlap,
    }
    with pytest.raises(ValueError):
        list(tool.invoke(params))


def test_character_overlap_with_variable_widths():
    splitter = FixedRecursiveCharacterTextSplitter(
        chunk_size=4,
        chunk_overlap=2,
        length_function=lambda texts: [len(t.encode()) for t in texts],
    )
    assert splitter.split_text("aébcéd") == ["aéb", "bcé", "éd"]
