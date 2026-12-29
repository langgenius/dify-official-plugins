import re
from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage

from .splitter.fixed_text_splitter import FixedRecursiveCharacterTextSplitter

# Match long runs without keeping a backtracking point per character.
_ALNUM = "a-z0-9À-ÖØ-öø-ÿ"
_UNICODE_WORD = r"[^\W\da-z_]++"
_CJK_PUNCTUATION = "。，、；：！？"
_URL_CONTEXT = frozenset(".:/@_+-" + _CJK_PUNCTUATION)
# Keep extractor links and images intact, including signed URLs and optional titles.
_MARKDOWN = (
    r"!?\[(?:[^\[\]\r\n]++|\[[^\[\]\r\n]*\])*+\]"
    r"\((?:https?://|mailto:)(?:[^\s()]++|\([^\s()]*\))++"
    r"""(?:[ \t]+(?:"[^"\n]*"|'[^'\n]*'))?\)"""
)
# Keep sentence punctuation and adjacent Markdown out of the URL.
_URL = (
    rf"https?://(?:[{_ALNUM}_~/#@$&'*+=%-]++|[.,;:?]|\([^\s()]*\)"
    r"|!(?!\[)|\[[^\[\]\s]*\](?!\()"
    rf"|(?<=[.?=&#-]){_UNICODE_WORD}"
    # After a slash, favor keeping a sentence over removing a possible path.
    rf"|(?<=/){_UNICODE_WORD}(?![{_CJK_PUNCTUATION}]))+(?<![.,;:!?])"
)
# Only try an address at the start of a candidate to avoid rescanning long words.
_LOCAL = rf"[{_ALNUM}_.+-]"
_EMAIL = rf"(?<!{_LOCAL}){_LOCAL}+@[{_ALNUM}-]+(?:\.[{_ALNUM}-]+)+"
_LINKS = re.compile(rf"(?P<markdown>{_MARKDOWN})|{_URL}|{_EMAIL}", re.IGNORECASE)
_EXTRA_NEWLINES = re.compile(r"(?:\r?\n){3,}+")
_EXTRA_SPACES = re.compile(
    r"(?:\r(?!\n)|[\t\f \u00a0\u1680\u180e\u2000-\u200a\u202f\u205f\u3000]){2,}+"
)


def _clean_text(text: str, separator: str, *, remove_links: bool, normalize: bool) -> str:
    if remove_links:
        # Protect markers like ###, but let the matcher see address and sentence punctuation.
        sections = (
            text.split(separator) if separator.strip() and separator not in _URL_CONTEXT else [text]
        )
        text = separator.join(_LINKS.sub(r"\g<markdown>", section) for section in sections)
    if normalize:
        # Removing a URL may leave a run of spaces or empty lines.
        text = _EXTRA_NEWLINES.sub(lambda m: "\r\n\r\n" if "\r\n\r\n" in m[0] else "\n\n", text)
        text = _EXTRA_SPACES.sub(" ", text)
    return text


class GeneralChunkTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        size = tool_parameters.get("max_chunk_length", 1000)
        overlap = tool_parameters.get("chunk_overlap_length")
        if overlap is None:
            # Leave at least half of a small chunk for new text by default.
            overlap = min(100, size // 2)
        splitter = FixedRecursiveCharacterTextSplitter(
            chunk_size=size,
            chunk_overlap=overlap,
            fixed_separator=tool_parameters.get("delimiter", "。"),
            separators=["\n\n", "。", ". ", " ", ""],
        )
        text = _clean_text(
            tool_parameters.get("input_variable", ""),
            splitter.fixed_separator,
            remove_links=tool_parameters.get("delete_all_urls_and_email_addresses") is True,
            normalize=tool_parameters.get("replace_consecutive_spaces_newlines_tabs") is True,
        )
        chunks = splitter.split_text(text)
        try:
            yield self.create_variable_message("result", chunks)
        except Exception as e:
            yield self.create_text_message(f"Error: {e}")
