import pytest

from tools.splitter.fixed_text_splitter import FixedRecursiveCharacterTextSplitter


@pytest.mark.parametrize(
    "separator,text",
    [
        ("。", "first。second"),
        ("😀", "first😀second"),
        (r"\n", "first\nsecond"),
        (r"。\n", "first。\nsecond"),
    ],
)
def test_fixed_separator_preserves_unicode_and_decodes_escapes(separator, text):
    splitter = FixedRecursiveCharacterTextSplitter.from_encoder(
        fixed_separator=separator,
        chunk_size=100,
        chunk_overlap=0,
    )
    assert splitter.split_text(text) == ["first", "second"]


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
    splitter = FixedRecursiveCharacterTextSplitter.from_encoder(
        fixed_separator=separator,
        chunk_size=100,
        chunk_overlap=0,
    )
    assert splitter.split_text(text) == expected
