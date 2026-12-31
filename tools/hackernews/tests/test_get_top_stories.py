import unittest
from unittest.mock import Mock, patch

from tools.get_top_stories import GetTopStoriesTool


def response(payload, status=200):
    result = Mock(status_code=status)
    result.json.return_value = payload
    return result


class TopStoriesTests(unittest.TestCase):
    def fetch(self, *details):
        tool = GetTopStoriesTool.from_credentials({})
        ids = list(range(1, len(details) + 1))
        with patch(
            "tools.get_top_stories.requests.get", side_effect=[response(ids), *details]
        ):
            messages = list(tool.invoke({"limit": 10}))
        return [m.message for m in messages if m.type.value != "log"]

    def test_missing_details_count_as_failures(self):
        text, data = self.fetch(
            response({"id": 1}), response(None), response({}, 503), response({"id": 4})
        )
        result = data.json_object
        self.assertEqual(result["failed_fetches"], 2)
        self.assertEqual(result["total_fetched"], 2)
        self.assertEqual([s["id"] for s in result["stories"]], [1, 4])
        self.assertIn("Failed to fetch details for 2 stories", text.text)

    def test_short_feed_does_not_count_unrequested_items(self):
        text, data = self.fetch(response({"id": 1}))
        self.assertEqual(data.json_object["failed_fetches"], 0)
        self.assertNotIn("Failed to fetch", text.text)

    def test_no_details_keeps_existing_message(self):
        (text,) = self.fetch(response(None))
        self.assertEqual(text.text, "Failed to fetch any story details")
