import unittest
from unittest.mock import patch

import requests

from tools.translate import GoogleTranslate


class TranslationRequestTests(unittest.TestCase):
    def translate(self):
        tool = GoogleTranslate.from_credentials({})
        (message,) = tool.invoke({"content": "private-example", "dest": "fr"})
        return message.message.text

    @patch("requests.Session.send")
    def test_http_error_omits_source_text(self, send):
        response = requests.Response()
        response.status_code = 429
        response.url = "https://example.test/translate?q=private-example"
        send.return_value = response
        self.assertEqual(self.translate(), "Translation request failed (HTTP 429).")

    @patch("requests.Session.send")
    def test_transport_errors_omit_request_details(self, send):
        for error, expected in [
            (requests.Timeout, "Translation request timed out. Please try again."),
            (
                requests.ConnectionError,
                "Could not reach the translation service. Please try again.",
            ),
        ]:
            with self.subTest(error=error):
                send.side_effect = error("private-example")
                self.assertEqual(self.translate(), expected)

    @patch("requests.Session.send")
    def test_success_preserves_segments_and_sets_timeout(self, send):
        response = requests.Response()
        response.status_code = 200
        response._content = b'[[["Bonjour "],["monde"]]]'
        send.return_value = response
        self.assertEqual(self.translate(), "Bonjour monde")
        self.assertEqual(send.call_args.kwargs["timeout"], (10, 60))

    @patch("requests.Session.send")
    def test_invalid_json_is_not_an_http_failure(self, send):
        response = requests.Response()
        response.status_code = 200
        response._content = b"not json"
        send.return_value = response
        self.assertEqual(
            self.translate(), "Error parsing translation response: invalid JSON."
        )
