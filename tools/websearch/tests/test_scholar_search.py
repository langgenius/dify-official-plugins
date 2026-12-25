import unittest
from unittest.mock import patch

from tools.scholar_search import ScholarSearchTool, SerplyApi


class ScholarResultsTests(unittest.TestCase):
    def test_complete_record_keeps_format_and_document_link(self):
        article = {
            "title": "Paper",
            "link": "https://example.org",
            "doc": {"link": "https://example.org/pdf"},
            "description": "Abstract",
            "cite": 0,
            "author": {"authors": [{"name": "A"}, {"name": "B"}]},
        }
        self.assertEqual(
            SerplyApi.parse_results({"articles": [article]}),
            "\nScholar results:\n Title: Paper\nLink: https://example.org/pdf\n"
            "Description: Abstract\nCite: 0\nAuthors: A, B\n---\n",
        )

    @patch("tools.scholar_search.requests.get")
    def test_partial_records_reach_the_tool_in_order(self, get):
        get.return_value.json.return_value = {
            "articles": [
                {"title": "First", "link": "https://example.org/1"},
                {"title": "Missing link"},
                {
                    "title": "Second",
                    "doc": {},
                    "link": "https://example.org/2",
                    "author": {"authors": [{}, {"name": "Ada"}]},
                },
            ]
        }
        tool = ScholarSearchTool.from_credentials({"serply_api_key": "test"})
        messages = list(tool.invoke({"query": "example"}))
        self.assertEqual(len(messages), 1)
        self.assertEqual(
            messages[0].message.text,
            "\nScholar results:\n Title: First\nLink: https://example.org/1\n---\n"
            "Title: Second\nLink: https://example.org/2\nAuthors: Ada\n---\n",
        )

    def test_null_metadata_uses_article_link(self):
        article = {
            "title": "Paper",
            "link": "https://example.org",
            "doc": None,
            "author": None,
            "description": None,
            "cite": None,
        }
        self.assertEqual(
            SerplyApi.parse_results({"articles": [article]}),
            "\nScholar results:\n Title: Paper\nLink: https://example.org\n---\n",
        )
