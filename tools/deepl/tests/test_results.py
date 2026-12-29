import unittest
from unittest.mock import patch

from deepl import DeepLClient

from tools.rephrase_text import DifyPluginPdmTemplateTool as RephraseTool
from tools.translate_text import DifyPluginPdmTemplateTool as TranslateTool


class DeepLResultTests(unittest.TestCase):
    def check_messages(self, tool_class, payload, expected, **options):
        tool = tool_class.from_credentials({"auth_key": "test"})
        params = {
            "text": "Hallo" if tool_class is RephraseTool else "Hello",
            "target_lang": "DE",
            **options,
        }
        with patch.object(DeepLClient, "_api_call", return_value=(200, "", payload)) as api:
            messages = list(tool.invoke(params))
        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[0].message.json_object, expected)
        self.assertEqual(messages[1].message.text, expected["text"])
        return api.call_args.kwargs["json"]

    def test_rephrase_uses_write_result(self):
        self.check_messages(
            RephraseTool,
            {
                "improvements": [
                    {
                        "text": "Guten Tag",
                        "detected_source_language": "DE",
                        "target_language": "DE",
                    }
                ]
            },
            {
                "text": "Guten Tag",
                "detected_source_lang": "DE",
                "billed_characters": None,
            },
        )

    def test_translation_keeps_billing_with_or_without_source_language(self):
        payload = {
            "translations": [
                {"text": "Hallo", "detected_source_language": "EN", "billed_characters": 5}
            ]
        }
        expected = {"text": "Hallo", "detected_source_lang": "EN", "billed_characters": 5}
        for options in ({}, {"source_lang": ""}, {"source_lang": "EN"}):
            with self.subTest(options=options):
                request = self.check_messages(TranslateTool, payload, expected, **options)
                if options.get("source_lang"):
                    self.assertEqual(request["source_lang"], "EN")
                else:
                    self.assertNotIn("source_lang", request)
