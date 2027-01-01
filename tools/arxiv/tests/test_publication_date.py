import unittest
from datetime import UTC, datetime
from unittest.mock import patch

import arxiv

from tools.arxiv_search import ArxivAPIWrapper


class ArxivPublicationDateTests(unittest.TestCase):
    @patch("tools.arxiv_search.arxiv.Client.results")
    def test_published_date_is_independent_of_revisions(self, results):
        published = datetime(2020, 1, 2, tzinfo=UTC)
        for updated in (published, datetime(2021, 3, 4, tzinfo=UTC)):
            with self.subTest(updated=updated):
                paper = arxiv.Result(
                    entry_id="https://arxiv.org/abs/2001.00001",
                    published=published,
                    updated=updated,
                    title="Example",
                    authors=[arxiv.Result.Author("A. Author")],
                    summary="Abstract.",
                )
                results.return_value = iter([paper])
                self.assertEqual(
                    ArxivAPIWrapper().run("Example"),
                    "Published: 2020-01-02\nTitle: Example\nAuthors: A. Author\nSummary: Abstract.",
                )

    @patch("tools.arxiv_search.arxiv.Client.results")
    def test_run_catches_errors_raised_during_result_iteration(self, results):
        for exc in (
            arxiv.HTTPError("https://export.arxiv.org/api/query", 3, 503),
            arxiv.UnexpectedEmptyPageError("https://export.arxiv.org/api/query", 1, {}),
            arxiv.ArxivError("https://export.arxiv.org/api/query", 1, "boom"),
        ):
            with self.subTest(exc=type(exc).__name__):
                def _failing_generator(error=exc):
                    raise error
                    yield  # pragma: no cover

                results.return_value = _failing_generator()
                response = ArxivAPIWrapper().run("Example")
                self.assertTrue(response.startswith("Arxiv exception: "), response)
