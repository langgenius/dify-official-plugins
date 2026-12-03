import pytest

from tools.entities.entities import ParentMode, Rule, Segmentation
from tools.index_processor.parent_child_index_processor import ParentChildIndexProcessor
from tools.splitter.fixed_text_splitter import FixedRecursiveCharacterTextSplitter


@pytest.mark.parametrize(
    "separator,text",
    [
        ("。", "first。second"),
        ("다.", "first다.second"),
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


def test_unicode_parent_and_child_separators():
    rule = Rule()
    rule.parent_mode = ParentMode.PARAGRAPH
    rule.segmentation = Segmentation(max_tokens=100, separator="다.")
    rule.subchunk_segmentation = Segmentation(max_tokens=50, separator="、")

    result = ParentChildIndexProcessor().transform("a、b다.c、d", rule)

    assert [(c.parent_content, c.child_contents) for c in result.parent_child_chunks] == [
        ("a、b", ["a", "b"]),
        ("c、d", ["c", "d"]),
    ]
