import re

from tools.entities.entities import Rule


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

            # Remove URL but keep Markdown image URLs
            # First, temporarily replace Markdown image URLs with a placeholder
            markdown_image_pattern = r"!\[.*?\]\((https?://[^\s)]+)\)"
            placeholders: list[str] = []

            def replace_with_placeholder(match, placeholders=placeholders):
                url = match.group(1)
                placeholder = f"__MARKDOWN_IMAGE_URL_{len(placeholders)}__"
                placeholders.append(url)
                return f"![image]({placeholder})"

            text = re.sub(markdown_image_pattern, replace_with_placeholder, text)

            # Now remove all remaining URLs
            url_pattern = r"https?://[^\s)]+"
            text = re.sub(url_pattern, "", text)

            # Finally, restore the Markdown image URLs
            for i, url in enumerate(placeholders):
                text = text.replace(f"__MARKDOWN_IMAGE_URL_{i}__", url)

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
