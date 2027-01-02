import unittest

from openai import OpenAI

from models.llm.llm import ModelScopeLargeLanguageModel

DEFAULT = "https://api-inference.modelscope.cn/v1"


class ModelScopeBaseUrlTests(unittest.TestCase):
    def check_base_url(self, credentials, expected):
        llm = ModelScopeLargeLanguageModel(model_schemas=[])
        with self.subTest(credentials=credentials):
            client = OpenAI(**llm.to_kwargs({"api_key": "test-key", **credentials}))
            self.assertEqual(str(client.base_url).rstrip("/"), expected)
            self.assertEqual(client.api_key, "test-key")

    def test_default_without_an_address(self):
        self.check_base_url({}, DEFAULT)
        for blank in (None, "", "   ", "/"):
            self.check_base_url({"endpoint_url": blank}, DEFAULT)

    def test_address_is_used(self):
        for url in (
            DEFAULT,
            "https://gateway.example/v1",
            "https://gateway.example/modelscope/v1",
            "http://127.0.0.1:8000/v1",
        ):
            self.check_base_url({"endpoint_url": url}, url)
            self.check_base_url({"endpoint_url": f" {url}/ "}, url)

    def test_address_is_completed(self):
        for url, expected in (
            ("https://api-inference.modelscope.cn", DEFAULT),
            ("https://api-inference.modelscope.cn/", DEFAULT),
            ("api-inference.modelscope.cn", DEFAULT),
            ("api-inference.modelscope.cn/v1", DEFAULT),
            ("http://127.0.0.1:8000", "http://127.0.0.1:8000/v1"),
        ):
            self.check_base_url({"endpoint_url": url}, expected)

    def test_full_chat_completions_url(self):
        for url, expected in (
            (f"{DEFAULT}/chat/completions", DEFAULT),
            (f"{DEFAULT}/chat/completions/", DEFAULT),
            ("https://gateway.example/chat/completions", "https://gateway.example"),
        ):
            self.check_base_url({"endpoint_url": url}, expected)


if __name__ == "__main__":
    unittest.main()
