import unittest
from unittest.mock import patch

import requests
from dify_plugin.errors.tool import ToolProviderCredentialValidationError

from provider.telegraph import TelegraphProvider


class TelegraphCredentialTests(unittest.TestCase):
    def setUp(self):
        self.provider = TelegraphProvider()
        self.send = self.enterContext(patch("requests.Session.send"))

    def test_validation_reads_account_without_publishing(self):
        self.send.return_value.json.return_value = {"ok": True, "result": {"short_name": "demo"}}
        self.provider.validate_credentials({"telegraph_access_token": "test"})
        self.send.assert_called_once()
        request = self.send.call_args.args[0]
        self.assertEqual(request.url, "https://api.telegra.ph/getAccountInfo")
        self.assertIn("access_token=test", request.body)

    def test_invalid_token_is_rejected(self):
        self.send.return_value.json.return_value = {"ok": False, "error": "ACCESS_TOKEN_INVALID"}
        with self.assertRaises(ToolProviderCredentialValidationError):
            self.provider.validate_credentials({"telegraph_access_token": "test"})

    def test_missing_token_never_creates_an_account(self):
        with self.assertRaises(ToolProviderCredentialValidationError):
            self.provider.validate_credentials({})
        self.send.assert_not_called()

    def test_request_failure_is_a_validation_error(self):
        self.send.side_effect = requests.Timeout("timeout")
        with self.assertRaises(ToolProviderCredentialValidationError):
            self.provider.validate_credentials({"telegraph_access_token": "test"})
