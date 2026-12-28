import unittest
from unittest.mock import patch

from dify_plugin.entities.tool import ToolInvokeMessage

from tools.telegraph import TelegraphTool


class TelegraphPublishTests(unittest.TestCase):
    def setUp(self):
        self.tool = TelegraphTool.from_credentials({"telegraph_access_token": "test"})
        self.params = {"p_title": "Example", "p_content": "**Hello**"}

    @patch("tools.telegraph.TelegraphAPI")
    def test_publish_creates_one_page_and_returns_its_link(self, client):
        url = "https://example.org/page"
        publish = client.return_value.create_page_md
        publish.return_value = url

        messages = list(self.tool.invoke(self.params))

        publish.assert_called_once_with("Example", "**Hello**")
        client.assert_called_once_with("test")
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0].type, ToolInvokeMessage.MessageType.LINK)
        self.assertEqual(messages[0].message.text, url)

    @patch("tools.telegraph.TelegraphAPI")
    def test_blank_token_never_creates_an_account(self, client):
        tool = TelegraphTool.from_credentials({"telegraph_access_token": " "})
        (message,) = tool.invoke(self.params)
        client.assert_not_called()
        self.assertEqual(message.type, ToolInvokeMessage.MessageType.TEXT)

    @patch("tools.telegraph.TelegraphAPI")
    def test_publish_failure_returns_one_error_without_retry(self, client):
        publish = client.return_value.create_page_md
        publish.side_effect = RuntimeError("Service unavailable")

        messages = list(self.tool.invoke(self.params))

        publish.assert_called_once_with("Example", "**Hello**")
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0].type, ToolInvokeMessage.MessageType.TEXT)
        self.assertEqual(
            messages[0].message.text, "Failed to publish: Service unavailable"
        )
