import unittest
from unittest.mock import patch

import requests
from dify_plugin.errors.tool import ToolProviderCredentialValidationError

from provider.nominatim import NominatimProvider


class ProviderTests(unittest.TestCase):
    @patch("requests.Session.send")
    def test_rejects_failed_search_responses(self, send):
        for status, body in [
            (503, b"[]"),
            (200, b"<html>"),
            (200, b'{"error":"invalid"}'),
        ]:
            with self.subTest(status=status, body=body):
                response = requests.Response()
                response.status_code = status
                response._content = body
                send.return_value = response
                with self.assertRaises(ToolProviderCredentialValidationError):
                    NominatimProvider()._validate_credentials({})

    @patch("requests.Session.send", side_effect=requests.Timeout())
    def test_rejects_timeout(self, send):
        with self.assertRaises(ToolProviderCredentialValidationError):
            NominatimProvider()._validate_credentials({})

    @patch("requests.Session.send")
    def test_accepts_empty_results_from_custom_instance(self, send):
        response = requests.Response()
        response.status_code = 200
        response._content = b"[]"
        send.return_value = response
        NominatimProvider()._validate_credentials(
            {"base_url": "https://example.test/maps"}
        )
        send.assert_called_once()
        self.assertTrue(
            send.call_args.args[0].url.startswith("https://example.test/maps/search?")
        )
        self.assertEqual(send.call_args.kwargs["timeout"], 10)
