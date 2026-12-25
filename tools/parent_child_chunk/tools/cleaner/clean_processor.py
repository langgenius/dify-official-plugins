import re

from tools.entities.entities import Rule

# As in General Chunker, allow a bracketed label, parentheses in the URL and a title.
_MARKDOWN_IMAGE = (
    r"!\[(?:[^\[\]\\\r\n]++|\\.|\[[^\[\]\r\n]*\])*+\]"
    r"\(https?://(?:[^\s()\\]++|\\\S|\([^\s()]*\))++"
    r"""(?:[ \t]+(?:"[^"\n]*"|'[^'\n]*'))?\)"""
)
# Stop a plain URL before an adjacent image.
_PLAIN_URL = r"https?://(?:[^\s)!]++|!(?!\[))++"
_LINKS = re.compile(rf"(?P<image>{_MARKDOWN_IMAGE})|{_PLAIN_URL}")


class CleanProcessor:
    @classmethod
    def clean(cls, text: str, rules: Rule) -> str:
        # default clean
        # remove invalid symbol
        text = re.sub(r"<\|", "<", text)
        text = re.sub(r"\|>", ">", text)
        text = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]", "", text)
        # Unicode  U+FFFE
        text = re.sub("\ufffe", "", text)

        return cls.apply_cleaning_options(text, rules)

    @staticmethod
    def apply_cleaning_options(text: str, rules: Rule) -> str:
        if rules.remove_urls_emails:
            # Include Latin-1 letters without swallowing adjacent CJK text.
            alnum = "a-zA-Z0-9À-ÖØ-öø-ÿ"
            local = rf"[{alnum}_.+¿¾-]"
            domain = rf"@[{alnum}-]+\.[{alnum}.-]+"
            # Match once per run of local-part characters and keep an opening ¿.
            text = re.sub(rf"(?<!{local})(¿?)(?:{local}+{domain})+", r"\1", text)

            # Keep the entire image after email cleanup. Plain URLs have no image group.
            text = _LINKS.sub(r"\g<image>", text)

        if rules.remove_extra_spaces:
            # Also collapse whitespace left by removed URLs and emails.
            pattern = r"\n{3,}"
            text = re.sub(pattern, "\n\n", text)
            pattern = (
                r"[\t\f\r\x20\u00a0\u1680\u180e\u2000-\u200a\u202f\u205f\u3000]{2,}"
            )
            text = re.sub(pattern, " ", text)
        return text

    def filter_string(self, text):
        return text
