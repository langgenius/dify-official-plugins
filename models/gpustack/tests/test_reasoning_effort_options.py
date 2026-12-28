"""Check the GPUStack reasoning controls at the Dify schema and HTTP request boundaries."""

# isort: off
from dify_plugin.entities.model.message import UserPromptMessage
from models.llm.llm import GPUStackLanguageModel

import json
import unittest
from itertools import product
from unittest.mock import patch

# isort: on


EFFORTS = ["none", "minimal", "low", "medium", "high", "xhigh"]
COMPLETION_EFFORTS = ["low", "medium", "high"]
FORMATS = ["none", "auto", "deepseek", "deepseek-legacy"]


class ReasoningEffortOptionsTests(unittest.TestCase):
    def setUp(self):
        self.model = GPUStackLanguageModel(model_schemas=[])
        self.credentials = {
            "endpoint_url": "http://gpustack.test/v1",
            "endpoint_model_name": "flash-route",
            "mode": "chat",
            "context_size": "8192",
            "agent_thought_support": "supported",
        }
        mock_post = patch("requests.post")
        self.post = mock_post.start()
        self.addCleanup(mock_post.stop)
        response = self.post.return_value
        response.status_code = 200
        response.encoding = "utf-8"

    def get_schema_rules(self, **credentials):
        rules = self.model.get_parameter_rules("display-name", {**self.credentials, **credentials})
        return {rule.name: rule for rule in rules}

    def invoke(self, parameters, **credentials):
        credentials = {**self.credentials, **credentials}
        if credentials["mode"] == "completion":
            response_type = "text_completion"
            choice = {"text": "OK", "finish_reason": "stop"}
        else:
            response_type = "chat.completion"
            choice = {"message": {"role": "assistant", "content": "OK"}, "finish_reason": "stop"}
        self.post.return_value.json.return_value = {
            "object": response_type,
            "choices": [choice],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }
        list(
            self.model.invoke(
                "display-name",
                credentials,
                [UserPromptMessage(content="Hello")],
                parameters,
                stream=False,
            )
        )
        return json.loads(self.post.call_args.kwargs["data"])

    def test_reasoning_models_advertise_the_standard_optional_controls(self):
        for support in ("supported", "only_thinking_supported"):
            with self.subTest(support=support):
                rules = self.get_schema_rules(agent_thought_support=support)
                self.assertEqual(rules["reasoning_effort"].options, EFFORTS)
                self.assertFalse(rules["reasoning_effort"].required)
                self.assertEqual(rules["reasoning_format"].options, FORMATS)
                self.assertFalse(rules["reasoning_format"].required)

    def test_non_reasoning_model_does_not_advertise_reasoning_controls(self):
        rules = self.get_schema_rules(agent_thought_support="not_supported")
        self.assertNotIn("reasoning_effort", rules)
        self.assertNotIn("reasoning_format", rules)

    def test_unsupported_effort_is_rejected_before_the_http_request(self):
        for model_mode, effort in (("chat", "off"), ("completion", "xhigh")):
            with self.subTest(model_mode=model_mode, effort=effort):
                with self.assertRaisesRegex(ValueError, "reasoning_effort"):
                    self.invoke({"reasoning_effort": effort}, mode=model_mode)
        self.post.assert_not_called()

    def test_explicit_effort_always_reaches_the_top_level(self):
        for mode, thinking, effort in product(("strict", "extended"), (None, True, False), EFFORTS):
            with self.subTest(mode=mode, thinking=thinking, effort=effort):
                parameters = {"reasoning_effort": effort}
                if thinking is not None:
                    parameters["enable_thinking"] = thinking
                body = self.invoke(parameters, compatibility_mode=mode)
                self.assertEqual(body["model"], "flash-route")
                self.assertEqual(body["reasoning_effort"], effort)
                if mode == "extended" and thinking is True:
                    self.assertEqual(body["chat_template_kwargs"]["reasoning_effort"], effort)
                else:
                    self.assertNotIn("reasoning_effort", body.get("chat_template_kwargs", {}))

    def test_thinking_only_model_mirrors_effort_when_using_extended_mode(self):
        body = self.invoke(
            {"reasoning_effort": "none"},
            compatibility_mode="extended",
            agent_thought_support="only_thinking_supported",
        )
        self.assertEqual(body["reasoning_effort"], "none")
        self.assertEqual(body["chat_template_kwargs"]["reasoning_effort"], "none")

    def test_omitting_reasoning_parameters_preserves_backend_defaults(self):
        for mode in ("strict", "extended"):
            with self.subTest(mode=mode):
                body = self.invoke({"enable_thinking": True}, compatibility_mode=mode)
                self.assertNotIn("reasoning_effort", body)
                self.assertNotIn("reasoning_effort", body.get("chat_template_kwargs", {}))
                self.assertNotIn("reasoning_format", body)

    def test_reasoning_format_is_only_forwarded_in_extended_mode(self):
        for mode, value in product(("strict", "extended"), FORMATS):
            with self.subTest(mode=mode, value=value):
                body = self.invoke({"reasoning_format": value}, compatibility_mode=mode)
                if mode == "extended":
                    self.assertEqual(body["reasoning_format"], value)
                else:
                    self.assertNotIn("reasoning_format", body)
                self.assertNotIn("reasoning_effort", body)

    def test_legacy_completions_keep_the_original_effort_schema(self):
        for support in ("supported", "only_thinking_supported"):
            with self.subTest(support=support):
                rules = self.get_schema_rules(mode="completion", agent_thought_support=support)
                self.assertEqual(rules["reasoning_effort"].options, COMPLETION_EFFORTS)
                self.assertFalse(rules["reasoning_effort"].required)
                self.assertEqual(rules["reasoning_format"].options, FORMATS)

    def test_legacy_completions_forward_effort_only_with_effective_thinking(self):
        policies = (
            ("supported", None, False),
            ("supported", False, False),
            ("supported", True, True),
            ("only_thinking_supported", None, True),
        )
        for mode, (support, toggle, thinking) in product(("strict", "extended"), policies):
            with self.subTest(mode=mode, support=support, toggle=toggle):
                parameters = {"reasoning_effort": "medium"}
                if toggle is not None:
                    parameters["enable_thinking"] = toggle
                body = self.invoke(
                    parameters, mode="completion", compatibility_mode=mode, agent_thought_support=support
                )
                self.assertEqual(self.post.call_args.args[0], "http://gpustack.test/v1/completions")
                self.assertEqual(body["prompt"], "Hello")
                self.assertNotIn("messages", body)
                if thinking:
                    self.assertEqual(body["reasoning_effort"], "medium")
                else:
                    self.assertNotIn("reasoning_effort", body)
                if thinking and mode == "extended":
                    self.assertEqual(body["chat_template_kwargs"]["reasoning_effort"], "medium")
                else:
                    self.assertNotIn("reasoning_effort", body.get("chat_template_kwargs", {}))


if __name__ == "__main__":
    unittest.main()
