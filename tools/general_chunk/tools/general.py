import re
from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage

from .splitter.fixed_text_splitter import FixedRecursiveCharacterTextSplitter

_MARKDOWN_IMAGE_OR_URL_OR_EMAIL_RE = re.compile(
    r"(?P<md_image>!\[[^\]\n]*\]\(https?://[^\s)]+(?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'))?\))"
    r"|https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'*+,;=%]+(?<![.,;:!?])"
    r"|[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+",
    re.IGNORECASE,
)
_CONSECUTIVE_NEWLINES_RE = re.compile(r"(?:\r\n|\n){3,}")
_CONSECUTIVE_SPACES_TABS_RE = re.compile(
    r"(?:\r(?!\n)|[\t\f\x20\u00a0\u1680\u180e\u2000-\u200a\u202f\u205f\u3000]){2,}"
)


def _clean_text(
    text: str,
    *,
    replace_consecutive_spaces_newlines_tabs: bool = False,
    delete_all_urls_and_email_addresses: bool = False,
) -> str:
    if delete_all_urls_and_email_addresses:
        text = _MARKDOWN_IMAGE_OR_URL_OR_EMAIL_RE.sub(lambda m: m.group("md_image") or "", text)

    if replace_consecutive_spaces_newlines_tabs:
        text = _CONSECUTIVE_NEWLINES_RE.sub(
            lambda m: "\r\n\r\n" if "\r\n" in m.group(0) else "\n\n", text
        )
        text = _CONSECUTIVE_SPACES_TABS_RE.sub(" ", text)

    return text


class GeneralChunkTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        """
        invoke general chunk tool
        """
        input_variable = tool_parameters.get("input_variable", "")
        max_tokens = tool_parameters.get("max_chunk_length", 1000)
        chunk_overlap = tool_parameters.get("chunk_overlap_length", 100)
        separator = tool_parameters.get("delimiter", "。")
        replace_consecutive_spaces_newlines_tabs = (
            tool_parameters.get("replace_consecutive_spaces_newlines_tabs", False) is True
        )
        delete_all_urls_and_email_addresses = (
            tool_parameters.get("delete_all_urls_and_email_addresses", False) is True
        )

        input_variable = _clean_text(
            input_variable,
            replace_consecutive_spaces_newlines_tabs=replace_consecutive_spaces_newlines_tabs,
            delete_all_urls_and_email_addresses=delete_all_urls_and_email_addresses,
        )

        character_splitter = FixedRecursiveCharacterTextSplitter.from_encoder(
            chunk_size=max_tokens,
            chunk_overlap=chunk_overlap,
            fixed_separator=separator,
            separators=["\n\n", "。", ". ", " ", ""],
        )

        chunks = character_splitter.split_text(input_variable)
        try:
            yield self.create_variable_message("result", chunks)
        except Exception as e:
            yield self.create_text_message(f"Error: {e}")
