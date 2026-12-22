from unittest.mock import Mock

import pytest
from dify_plugin.core.runtime import Session
from dify_plugin.entities.tool import ToolRuntime

from tools.general import GeneralChunkTool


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
        pytest.param("a\n\nb\n\nlast", 5, 0, ["a\n\nb", "last"], id="paragraph-boundaries"),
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
    ],
)
def test_general_chunk_word_boundaries(text, max_length, overlap, expected):
    tool = GeneralChunkTool(
        runtime=ToolRuntime(credentials={}, user_id=None, session_id=None),
        session=Mock(spec=Session),
    )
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
