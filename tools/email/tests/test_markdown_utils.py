from tools.markdown_utils import convert_markdown_to_html


def test_fenced_headings_stay_in_code():
    code = "# comment\nTitle\n===\nSubtitle\n---"
    source = f"```sh\n{code}\n```\n# After"
    html, plain = convert_markdown_to_html(source)

    assert f"<code>{code}</code>" in html
    assert html.count("<h1 ") == 1
    assert ">After</h1>" in html
    assert plain == source


def test_fence_before_dashes_and_normal_setext_heading():
    html, _ = convert_markdown_to_html("```yaml\n---\nkey: value\n```\nAfter\n---")

    assert "<code>---\nkey: value</code>" in html
    assert ">After</h2>" in html


def test_fenced_markup_displays_literally():
    source = "```html\n<b>A & B</b>\n```"
    html, plain = convert_markdown_to_html(source)

    assert "<code>&lt;b&gt;A &amp; B&lt;/b&gt;</code>" in html
    assert plain == source


def test_unclosed_fence_keeps_remaining_lines():
    html, _ = convert_markdown_to_html("```\n# comment\n  indented")

    assert "<code># comment\n  indented</code>" in html
