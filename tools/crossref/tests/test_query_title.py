import json
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from requests import Response

from tools.query_title import CrossRefQueryTitleAPI, CrossRefQueryTitleTool


def page(items, interval="1s"):
    response = Response()
    response.status_code = 200
    response.headers.update({"x-rate-limit-limit": "1", "x-rate-limit-interval": interval})
    response._content = json.dumps({"status": "ok", "message": {"items": items}}).encode()
    return response


class TitleQueryTests(unittest.TestCase):
    @patch("requests.Session.send")
    def test_title_and_contact_round_trip_as_separate_parameters(self, send):
        send.return_value = page([])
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

    @patch("tools.query_title.time.sleep")
    @patch("requests.Session.send")
    def test_sdk_fuzzy_search_honors_the_limit(self, send, sleep):
        tool = CrossRefQueryTitleTool.from_credentials({"mailto": "reader@example.org"})

        def get_page(request, **kwargs):
            params = parse_qs(urlsplit(request.url).query)
            start, size = int(params["offset"][0]), int(params["rows"][0])
            return page([{"index": i} for i in range(start, start + size)])

        send.side_effect = get_page
        for options, expected in [
            ({}, 50),
            ({"limit": None}, 50),
            ({"limit": ""}, 50),
            ({"limit": 0}, 0),
            ({"limit": 7}, 7),
            ({"limit": 51}, 51),
            ({"limit": 100}, 100),
            ({"limit": 1001}, 1000),
        ]:
            with self.subTest(options=options):
                send.reset_mock()
                params = {"query": "Title", "fuzzy_query": True, **options}
                messages = list(tool.invoke(params))
                self.assertEqual(
                    [m.message.json_object["index"] for m in messages], list(range(expected))
                )
                self.assertEqual(send.call_count, (expected + 49) // 50)

    @patch("tools.query_title.time.sleep")
    @patch("requests.Session.send")
    def test_exact_search_stops_at_first_match(self, send, sleep):
        api = CrossRefQueryTitleAPI("reader@example.org")
        match = {"title": ["TITLE"], "DOI": "first"}
        send.side_effect = [
            page([{"title": ["Other"]}] * 50, interval="2s"),
            page([{}, {"title": []}, match, {"title": ["Title"], "DOI": "second"}]),
        ]
        self.assertEqual(api.query("Title", rows=150), [match])
        self.assertEqual(send.call_count, 2)
        sleep.assert_called_once_with(2)

    @patch("tools.query_title.time.sleep")
    @patch("requests.Session.send")
    def test_short_page_ends_both_search_modes_without_sleep(self, send, sleep):
        api = CrossRefQueryTitleAPI("reader@example.org")
        items = [{"title": ["Other"]}]
        send.return_value = page(items)
        for fuzzy in (False, True):
            with self.subTest(fuzzy=fuzzy):
                send.reset_mock()
                result = api.query("Title", rows=1000, fuzzy_query=fuzzy)
                self.assertEqual(result, items if fuzzy else [])
                send.assert_called_once()
                sleep.assert_not_called()
