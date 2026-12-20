import pytest
from dify_plugin.entities.tool import ToolRuntime

from tools.parent_child_chunk import ParentChildChunkTool


@pytest.mark.parametrize("parent_mode", ["paragraph", "full_doc"])
@pytest.mark.parametrize(
    "remove_spaces,remove_links,expected",
    [
        (False, False, "one   two https://example.org user@example.org three"),
        (True, False, "one two https://example.org user@example.org three"),
        (False, True, "one   two   three"),
        (True, True, "one two three"),
    ],
)
def test_cleaning_options_apply_to_parent_and_children(
    parent_mode, remove_spaces, remove_links, expected
):
    tool = ParentChildChunkTool(
        runtime=ToolRuntime(credentials={}, user_id=None, session_id=None),
        session=None,
    )
    (result,) = tool.invoke(
        {
            "input_text": "one   two https://example.org user@example.org three\nnext",
            "parent_mode": parent_mode,
            "remove_extra_spaces": remove_spaces,
            "remove_urls_emails": remove_links,
        }
    )

    (parent,) = result.message.variable_value.parent_child_chunks
    assert parent.parent_content == f"{expected}\nnext"
    assert parent.child_contents == [expected, "next"]
