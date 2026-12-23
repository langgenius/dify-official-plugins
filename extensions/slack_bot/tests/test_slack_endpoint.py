import hmac
import json
import time
from unittest import TestCase
from unittest.mock import Mock, patch

from werkzeug import Request

from endpoints.slack import SlackEndpoint


SIGNING_SECRET = "test-signing-secret"
CHALLENGE = b'{ "type": "url_verification", "challenge": "hello" }\n'


def signed_headers(body: bytes, timestamp: int | None = None) -> dict[str, str]:
    timestamp = int(time.time()) if timestamp is None else timestamp
    digest = hmac.digest(SIGNING_SECRET.encode(), f"v0:{timestamp}:".encode() + body, "sha256")
    return {"X-Slack-Request-Timestamp": str(timestamp), "X-Slack-Signature": f"v0={digest.hex()}"}


class SlackEndpointTest(TestCase):
    def setUp(self):
        self.session = Mock()
        self.settings = {"signing_secret": SIGNING_SECRET, "bot_token": "test-token", "app": {"app_id": "test-app"}}

    def invoke(self, body, headers):
        request = Request.from_values(method="POST", data=body, content_type="application/json", headers=headers)
        return SlackEndpoint(self.session).invoke(request, {}, self.settings)

    def test_signed_url_verification(self):
        response = self.invoke(CHALLENGE, signed_headers(CHALLENGE))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"challenge": "hello"})

    def test_rejects_unverified_requests_before_handling_challenges_or_retries(self):
        headers = signed_headers(CHALLENGE)
        cases = {
            "unsigned": {},
            "unsigned retry": {"X-Slack-Retry-Num": "1"},
            "expired": signed_headers(CHALLENGE, int(time.time()) - 600),
            "malformed timestamp": {**headers, "X-Slack-Request-Timestamp": "invalid"},
            "malformed signature": {**headers, "X-Slack-Signature": "é"},
        }
        for case, request_headers in cases.items():
            with self.subTest(case=case):
                self.assertEqual(self.invoke(CHALLENGE, request_headers).status_code, 401)

    def test_existing_endpoint_without_signing_secret(self):
        del self.settings["signing_secret"]
        self.assertEqual(self.invoke(CHALLENGE, signed_headers(CHALLENGE)).status_code, 401)

    def test_only_authentic_mentions_invoke_the_app_and_reply(self):
        event = {"type": "app_mention", "text": "<@bot> hello", "channel": "test-channel"}
        body = json.dumps({"type": "event_callback", "event": event}).encode()
        headers = signed_headers(body)
        self.session.app.chat.invoke.return_value = {"answer": "Hi"}
        with patch("endpoints.slack.WebClient") as client:
            client.return_value.chat_postMessage.return_value.data = {"ok": True}
            self.assertEqual(self.invoke(body + b"\n", headers).status_code, 401)
            self.assertEqual(self.invoke(body, headers).get_json(), {"ok": True})
            self.assertEqual(self.invoke(body, {**headers, "X-Slack-Retry-Num": "1"}).get_data(), b"ok")

        self.session.app.chat.invoke.assert_called_once_with(
            app_id="test-app", query="hello", inputs={}, response_mode="blocking"
        )
        client.assert_called_once_with(token="test-token")
        client.return_value.chat_postMessage.assert_called_once()
