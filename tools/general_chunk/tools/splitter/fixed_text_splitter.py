"""Functionality for splitting text."""

from __future__ import annotations

import codecs
from typing import Any

from .text_splitter import RecursiveCharacterTextSplitter


def _decode_fixed_separator(fixed_separator: str) -> str:
    try:
        return codecs.decode(fixed_separator.encode("raw_unicode_escape"), "unicode_escape")
    except UnicodeDecodeError:
        return fixed_separator


class FixedRecursiveCharacterTextSplitter(RecursiveCharacterTextSplitter):
    def __init__(self, fixed_separator: str = "\n\n", **kwargs: Any):
        super().__init__(**kwargs)
        self.fixed_separator = _decode_fixed_separator(fixed_separator)

    def split_text(self, text: str) -> list[str]:
        """Split incoming text and return chunks."""
        if self.fixed_separator:
            chunks = text.split(self.fixed_separator)
        else:
            chunks = [text]

        final_chunks = []
        chunks_lengths = self._length_function(chunks)
        for chunk, chunk_length in zip(chunks, chunks_lengths):
            if chunk_length > self._chunk_size:
                final_chunks.extend(self.recursive_split_text(chunk))
            else:
                final_chunks.append(chunk)

        # Consecutive (or leading/trailing) separators yield empty chunks, which
        # embedding models reject. Drop them here so indexing does not fail.
        return [chunk for chunk in final_chunks if chunk and chunk.strip()]

    def recursive_split_text(self, text: str) -> list[str]:
        """Split incoming text and return chunks."""

        final_chunks = []
        separator = self._separators[-1]
        new_separators = []

        for i, _s in enumerate(self._separators):
            if _s == "":
                separator = _s
                break
            if _s in text:
                separator = _s
                new_separators = self._separators[i + 1 :]
                break

        if not separator:
            return self._split_characters(text)

        splits = text.split() if separator == " " else text.split(separator)
        splits = [s for s in splits if (s not in {"", "\n"})]
        _good_splits = []
        _good_splits_lengths = []  # cache the lengths of the splits
        # str.split removes the separator. Restore it and count its length when merging.
        s_lens = self._length_function(splits)
        for s, s_len in zip(splits, s_lens):
            if s_len < self._chunk_size:
                _good_splits.append(s)
                _good_splits_lengths.append(s_len)
            else:
                if _good_splits:
                    merged_text = self._merge_splits(_good_splits, separator, _good_splits_lengths)
                    final_chunks.extend(merged_text)
                    _good_splits = []
                    _good_splits_lengths = []
                if not new_separators:
                    final_chunks.append(s)
                else:
                    other_info = self._split_text(s, new_separators)
                    final_chunks.extend(other_info)

        if _good_splits:
            merged_text = self._merge_splits(_good_splits, separator, _good_splits_lengths)
            final_chunks.extend(merged_text)

        return final_chunks
