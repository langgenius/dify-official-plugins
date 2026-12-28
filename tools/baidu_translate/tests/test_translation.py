import unittest
from unittest.mock import patch

from tools.fieldtranslate import BaiduFieldTranslateTool
from tools.translate import BaiduTranslateTool


class TranslationTests(unittest.TestCase):
    def check_response(self, query, response, expected):
        for tool_class in (BaiduTranslateTool, BaiduFieldTranslateTool):
            with self.subTest(tool=tool_class.__name__):
                tool = tool_class.from_credentials({"appid": "test", "secret": "test"})
                params = {"q": query, "from": "en", "to": "zh"}
                if tool_class is BaiduFieldTranslateTool:
                    params["domain"] = "it"
                with patch("requests.post") as post:
                    post.return_value.json.return_value = response
                    if expected is None:
                        with self.assertRaisesRegex(ValueError, "no translation results"):
                            list(tool.invoke(params))
                    else:
                        messages = list(tool.invoke(params))
                        self.assertEqual([m.message.text for m in messages], [expected])
                post.assert_called_once()

    def test_multiple_results_preserve_order_and_empty_lines(self):
        self.check_response(
            "Hello\n\nWorld",
            {"trans_result": [{"dst": "你好"}, {"dst": ""}, {"dst": "世界"}]},
            "你好\n\n世界",
        )

    def test_single_result_has_no_trailing_newline(self):
        self.check_response("Hello", {"trans_result": [{"dst": "你好"}]}, "你好")

    def test_empty_result_list_is_not_a_translation(self):
        self.check_response("Hello", {"trans_result": []}, None)

    def test_api_error_keeps_code_and_message(self):
        self.check_response(
            "Hello",
            {"error_code": "52001", "error_msg": "Timeout"},
            "52001: Timeout",
        )
