import unittest
from unittest.mock import patch
from urllib.parse import unquote, urlsplit

from tools.jina_search import JinaSearchTool


class JinaSearchTests(unittest.TestCase):
    @patch("requests.Session.send")
    def test_query_round_trips_as_one_path_segment(self, send):
        send.return_value.text = "results"
        tool = JinaSearchTool.from_credentials({"api_key": "example"})
        for query in (
            "C# tutorial",
            "why? a=b&c=d",
            "A/B",
            "literal %2F",
            "中文 搜索",
            "plain",
        ):
            with self.subTest(query=query):
                (message,) = tool.invoke({"query": query, "no_cache": True})
                request = send.call_args.args[0]
                self.assertEqual(urlsplit(request.url).netloc, "s.jina.ai")
                self.assertEqual(request.path_url.count("/"), 1)
                self.assertNotIn("?", request.path_url)
                self.assertEqual(unquote(request.path_url), "/" + query)
                self.assertEqual(request.headers["X-No-Cache"], "true")
                self.assertEqual(request.headers["Authorization"], "Bearer example")
                self.assertEqual(message.message.text, "results")
