import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from requests import Response

from tools.query_title import CrossRefQueryTitleAPI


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
