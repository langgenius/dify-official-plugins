import unittest
from unittest.mock import MagicMock, patch

from dify_plugin.entities.tool import ToolRuntime

from tools.wolframalpha import WolframAlphaTool


class WolframAlphaResultTests(unittest.TestCase):
    def invoke(self, **fields):
        tool = WolframAlphaTool(
            runtime=ToolRuntime(
                credentials={"appid": "test"}, user_id=None, session_id=None
            ),
            session=MagicMock(),
        )
        with patch("tools.wolframalpha.get") as get:
            get.return_value.json.return_value = {
                "queryresult": {"success": True, **fields}
            }
            messages = list(tool.invoke({"query": "2+2"}))
            get.assert_called_once()
        return [(m.type.value, m.message.text) for m in messages]

    def test_source_does_not_hide_answer(self):
        url = "https://example.org/source"
        messages = self.invoke(
            sources={"url": url}, pods=[{"subpods": [{"plaintext": "4"}]}]
        )
        self.assertEqual(messages, [("link", url), ("text", "4")])

    def test_answer_without_source(self):
        self.assertEqual(
            self.invoke(pods=[{"subpods": [{"plaintext": "4"}]}]), [("text", "4")]
        )

    def test_source_without_answer_keeps_fallback(self):
        url = "https://example.org/source"
        self.assertEqual(
            self.invoke(sources={"url": url}),
            [("link", url), ("text", "No result found")],
        )

    def test_empty_results(self):
        for pods in ([], [{"subpods": []}]):
            with self.subTest(pods=pods):
                self.assertEqual(self.invoke(pods=pods), [("text", "No result found")])

    def test_first_available_plaintext(self):
        pods = [
            {"subpods": []},
            {"subpods": [{"plaintext": ""}, {"plaintext": "4"}, {"plaintext": "four"}]},
        ]
        self.assertEqual(self.invoke(pods=pods), [("text", "4")])

    def test_blank_query_stops_before_request_or_credential_check(self):
        for credentials in ({"appid": "test"}, {}):
            tool = WolframAlphaTool.from_credentials(credentials)
            for params in ({}, {"query": None}, {"query": ""}, {"query": "  \t\n"}):
                with self.subTest(has_appid=bool(credentials), params=params):
                    with patch("tools.wolframalpha.get") as get:
                        get.return_value.json.return_value = {
                            "queryresult": {"success": True}
                        }
                        messages = list(tool.invoke(params))
                        get.assert_not_called()
                    self.assertEqual(
                        [m.message.text for m in messages], ["Please input query"]
                    )
