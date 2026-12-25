import pytest
from dify_plugin.entities.tool import ToolRuntime

from tools.parent_child_chunk import ParentChildChunkTool


@pytest.fixture
def tool():
    return ParentChildChunkTool(
        runtime=ToolRuntime(credentials={}, user_id=None, session_id=None),
        session=None,
    )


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
    tool, parent_mode, remove_spaces, remove_links, expected
):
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


@pytest.mark.parametrize("parent_mode", ["paragraph", "full_doc"])
@pytest.mark.parametrize(
    "prefix,content",
    [
        ("", "![map](https://cdn.example/map.png) ![](http://cdn.example/icon.png)"),
        ("https://example.org", "![map](https://cdn.example/map.png)"),
        ("", '![local](a.png) and ![图 [1]](https://cdn.example/chart(1).png "Q1")'),
        ("", r"![close \]](https://cdn.example/icon\).png)"),
        ("", "__MARKDOWN_IMAGE_URL_0__ ![image](https://cdn.example/a.png)"),
    ],
)
def test_url_cleanup_preserves_markdown_images(tool, parent_mode, prefix, content):
    (result,) = tool.invoke(
        {
            "input_text": f"See {prefix}{content}\nnext",
            "parent_mode": parent_mode,
            "remove_urls_emails": True,
        }
    )

    (parent,) = result.message.variable_value.parent_child_chunks
    assert parent.parent_content == f"See {content}\nnext"
    assert parent.child_contents == [f"See {content}", "next"]
