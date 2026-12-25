import unittest
from unittest.mock import patch

import arxiv

from tools.arxiv_search import ArxivAPIWrapper


class ArxivSearchTests(unittest.TestCase):
    @patch.object(arxiv.Client, "_parse_feed")
    def test_http_error_during_iteration_returns_existing_error_message(
        self, parse_feed
    ):
        error = arxiv.HTTPError("https://example.org/query", retry=3, status=503)
        parse_feed.side_effect = error

        self.assertEqual(ArxivAPIWrapper().run("Example"), f"Arxiv exception: {error}")
        parse_feed.assert_called_once()

    @patch.object(arxiv.Client, "results", return_value=iter(()))
    def test_empty_results_keep_no_results_message(self, results):
        self.assertEqual(
            ArxivAPIWrapper().run("Example"), "No good Arxiv Result was found"
        )
