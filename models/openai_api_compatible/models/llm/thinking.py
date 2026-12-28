"""Incrementally remove reasoning blocks without buffering the model's answer."""


class ThinkFilter:
    def __init__(self):
        self.json_depth = 0
        self.in_string = False
        self.escaped = False
        self.hidden = False
        self.trim = False
        self.pending = ""
        self.fence: tuple[str, int] | None = None
        self.closing = False
        self.inline = 0
        self.line_start = True
        self.marker = ""
        self.width = 0

    def _track_code(self, char: str) -> None:
        """Count Markdown delimiters even when their characters arrive separately."""
        if self.line_start and not self.width and char in " \t":
            return
        is_marker = char in "`~" if self.line_start else char == "`" and not self.fence
        if is_marker and (not self.width or char == self.marker):
            self.marker = char
            self.width += 1
            return
        if self.line_start and self.width >= 3:
            if not self.fence:
                self.fence = (self.marker, self.width)
            elif self.marker == self.fence[0] and self.width >= self.fence[1]:
                self.closing = True
        elif self.width and self.marker == "`" and not self.fence:
            if not self.inline:
                self.inline = self.width
            elif self.width == self.inline:
                self.inline = 0
        self.width = 0
        if self.closing:
            # A marker with an info string inside an example is not a closing fence.
            if char == "\n":
                self.fence = None
            self.closing = char in " \t\r"
        self.line_start = char == "\n"
        if self.line_start:
            self.inline = 0

    def _track_json(self, char: str) -> None:
        """Treat tags in JSON string values as data, including prompt-only JSON."""
        if self.in_string:
            if char == '"' and not self.escaped:
                self.in_string = False
            self.escaped = char == "\\" and not self.escaped
        elif char in "{[":
            self.json_depth += 1
        elif self.json_depth:
            if char in "}]":
                self.json_depth -= 1
            elif char == '"':
                self.in_string = True

    def flush(self) -> str:
        tail, self.pending = self.pending, ""
        return "" if self.hidden else tail

    def feed(self, text: str, *, complete: bool = False) -> str:
        """Keep only a possible split tag between calls. A complete response can
        also preserve a literal unmatched opening tag, unlike a live stream.
        """
        text = self.pending + text
        self.pending = ""
        visible = []
        opening = start = pos = 0
        while pos < len(text):
            char = text[pos]
            if not self.in_string and (
                self.line_start or self.closing or self.width or char in "\n`"
            ):
                self._track_code(char)
            in_code = self.fence or self.inline
            if not self.hidden and not in_code:
                self._track_json(char)

            if self.trim:
                if char.isspace():
                    pos += 1
                    start = pos
                    continue
                self.trim = False

            if char == "<" and not in_code and not self.in_string:
                tag = "</think>" if self.hidden else "<think>"
                if text.startswith(tag, pos):
                    if not self.hidden:
                        visible.append(text[start:pos])
                        opening = pos
                    self.trim = self.hidden
                    self.hidden = not self.hidden
                    # The answer may start directly with a Markdown fence.
                    self.line_start = not self.hidden
                    pos += len(tag)
                    start = pos
                    continue
                if not complete and len(text) - pos < len(tag) and tag.startswith(text[pos:]):
                    self.pending = text[pos:]
                    break
            pos += 1

        if not self.hidden:
            visible.append(text[start:pos])
        elif complete:
            visible.append(text[opening:])
        return "".join(visible)
