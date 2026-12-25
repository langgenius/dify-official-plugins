import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from requests import Response

from tools.query_title import CrossRefQueryTitleAPI, CrossRefQueryTitleTool


class TitleQueryTests(unittest.TestCase):
    @patch("requests.Session.send")
    def test_title_and_contact_round_trip_as_separate_parameters(self, send):
        response = Response()
        response.status_code = 200
        response.headers.update(
            {"x-ratelimit-limit": "50", "x-ratelimit-interval": "1s"}
        )
        response._content = b'{"status":"ok","message":{"items":[]}}'
        send.return_value = response
        contact = "reader+papers@example.org"
        api = CrossRefQueryTitleAPI(contact)

        for title in ("Research & Development", "C++ and C# 编程", "Simple title"):
            with self.subTest(title=title):
                api._query(title, rows=7, offset=14, sort="published", order="asc")
                url = urlsplit(send.call_args.args[0].url)
                self.assertEqual(url.fragment, "")
                self.assertEqual(
                    parse_qs(url.query),
                    {
                        "query.bibliographic": [title],
                        "rows": ["7"],
                        "offset": ["14"],
                        "sort": ["published"],
                        "order": ["asc"],
                        "mailto": [contact],
                    },
                )

    @patch.object(CrossRefQueryTitleAPI, "query", return_value=[])
    def test_tool_uses_configured_limit(self, query):
        tool = CrossRefQueryTitleTool.from_credentials({"mailto": "reader@example.org"})
        for params, expected in [({}, 50), ({"limit": 7}, 7), ({"limit": 0}, 0)]:
            with self.subTest(params=params):
                list(tool.invoke({"query": "Title", **params}))
                self.assertEqual(query.call_args.args[1], expected)

    @patch("tools.query_title.time.sleep")
    def test_fuzzy_pages_stay_within_limit(self, sleep):
        for limit in (0, 51, 100, 1001):
            with self.subTest(limit=limit):
                api = CrossRefQueryTitleAPI("reader@example.org")

                def page(query, rows, offset=0, api=api, **kwargs):
                    api.rate_limit = 10
                    return list(range(offset, offset + rows))

                with patch.object(api, "_query", side_effect=page) as fetch:
                    results = api.query("Title", rows=limit, fuzzy_query=True)
                expected = min(limit, api.max_limit)
                self.assertEqual(results, list(range(expected)))
                self.assertEqual(fetch.call_count, (expected + 49) // 50)

    @patch("tools.query_title.time.sleep")
    def test_exact_search_stops_at_first_match(self, sleep):
        api = CrossRefQueryTitleAPI("reader@example.org")
        match = [{"title": ["Title"]}]
        with patch.object(api, "_query", side_effect=[[], match]) as fetch:
            self.assertEqual(api.query("Title", rows=150), match)
        self.assertEqual(fetch.call_count, 2)
        sleep.assert_called_once()

    @patch.object(CrossRefQueryTitleAPI, "_query", return_value=[{"DOI": "example"}])
    def test_short_fuzzy_page_ends_search(self, fetch):
        api = CrossRefQueryTitleAPI("reader@example.org")
        self.assertEqual(
            api.query("Title", rows=51, fuzzy_query=True), fetch.return_value
        )
        fetch.assert_called_once()
