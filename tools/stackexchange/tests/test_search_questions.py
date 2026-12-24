import unittest
from unittest.mock import MagicMock, patch

from dify_plugin.entities.tool import ToolRuntime

from tools.searchStackExQuestions import SearchStackExQuestionsTool


class SearchQuestionsTests(unittest.TestCase):
    @patch("tools.searchStackExQuestions.requests.get")
    def test_accepted_filter_and_title(self, get):
        get.return_value.status_code = 200
        get.return_value.text = '{"items": [{"question_id": 42}]}'
        tool = SearchStackExQuestionsTool(
            runtime=ToolRuntime(credentials={}, user_id=None, session_id=None),
            session=MagicMock(),
        )
        options = {
            "site": "stackoverflow",
            "sort": "relevance",
            "order": "desc",
            "pagesize": 10,
        }
        for enabled, tags in [
            (True, {"tagged": "python", "nottagged": "django"}),
            (False, {}),
        ]:
            with self.subTest(enabled=enabled):
                get.reset_mock()
                messages = list(
                    tool.invoke(
                        {
                            **options,
                            **tags,
                            "intitle": "list slicing",
                            "accepted": enabled,
                        }
                    )
                )
                expected = {**options, **tags, "title": "list slicing"}
                if enabled:
                    expected["accepted"] = "true"
                get.assert_called_once_with(
                    "https://api.stackexchange.com/2.3/search/advanced", params=expected
                )
                self.assertEqual(len(messages), 1)
                self.assertEqual(
                    messages[0].message.json_object, {"items": [{"question_id": 42}]}
                )
