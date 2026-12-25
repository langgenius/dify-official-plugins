import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from requests import Response

from tools.searxng_search import SearXNGSearchTool


class SearchTimeRangeTests(unittest.TestCase):
    def search_params(self, **options):
        tool = SearXNGSearchTool.from_credentials(
            {"searxng_base_url": "https://example.org/search"}
        )
        response = Response()
        response.status_code = 200
        response._content = b'{"results": [{"title": "Example"}]}'
        with patch("requests.Session.send", return_value=response) as send:
            messages = list(tool.invoke({"query": "example", **options}))
        self.assertEqual(messages[0].message.json_object, {"title": "Example"})
        return parse_qs(
            urlsplit(send.call_args.args[0].url).query, keep_blank_values=True
        )

    def test_unset_time_range_does_not_restrict_search(self):
        for options in ({}, {"time_range": None}, {"time_range": ""}):
            with self.subTest(options=options):
                self.assertEqual(
                    self.search_params(**options),
                    {"q": ["example"], "format": ["json"], "categories": ["general"]},
                )

    def test_explicit_time_ranges_are_forwarded(self):
        for value in ("day", "week", "month", "year"):
            with self.subTest(value=value):
                params = self.search_params(time_range=value, search_type="news")
                self.assertEqual(params["time_range"], [value])
                self.assertEqual(params["categories"], ["news"])
