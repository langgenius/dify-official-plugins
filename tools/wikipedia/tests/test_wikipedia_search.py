import unittest
from unittest.mock import MagicMock, patch

from dify_plugin.entities.tool import ToolRuntime

from tools.wikipedia_search import WikiPediaSearchTool


class WikipediaSearchTests(unittest.TestCase):
    def setUp(self):
        self.tool = WikiPediaSearchTool(
            runtime=ToolRuntime(credentials={}, user_id=None, session_id=None),
            session=MagicMock(),
        )
        self.summarize = self.tool.session.model.summary.invoke
        self.summarize.return_value = "Summary"

    @patch("tools.wikipedia_search.wikipedia")
    def test_blank_queries_stop_before_search_and_summary(self, wiki):
        for params in ({}, {"query": ""}, {"query": "  \t\n"}):
            with self.subTest(params=params):
                wiki.reset_mock()
                self.summarize.reset_mock()
                messages = list(self.tool.invoke(params))
                self.assertEqual(
                    [m.message.text for m in messages], ["Please input query"]
                )
                wiki.languages.assert_not_called()
                wiki.search.assert_not_called()
                self.summarize.assert_not_called()

    @patch("tools.wikipedia_search.wikipedia")
    def test_valid_query_uses_selected_language_and_summary(self, wiki):
        wiki.languages.return_value = {"fr": "French"}
        wiki.search.return_value = ["Paris"]
        wiki.page.return_value.summary = "Une ville."
        messages = list(self.tool.invoke({"query": "Paris", "language": "fr"}))
        wiki.set_lang.assert_called_once_with("fr")
        wiki.search.assert_called_once_with("Paris")
        self.summarize.assert_called_once_with(
            text="Page: Paris\nSummary: Une ville.", instruction=""
        )
        self.assertEqual([m.message.text for m in messages], ["Summary"])

    @patch("tools.wikipedia_search.wikipedia")
    def test_no_usable_pages_skip_summary(self, wiki):
        wiki.exceptions.PageError = LookupError
        wiki.exceptions.DisambiguationError = ValueError
        wiki.page.side_effect = [LookupError(), ValueError()]
        for titles in ([], ["Missing", "Ambiguous"]):
            with self.subTest(titles=titles):
                wiki.search.return_value = titles
                messages = list(self.tool.invoke({"query": "Example"}))
                self.assertEqual(
                    [m.message.text for m in messages],
                    ["No good Wikipedia Search Result was found"],
                )
                self.summarize.assert_not_called()
