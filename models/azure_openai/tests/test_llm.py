"""
Tests for AzureOpenAILargeLanguageModel

Covers regression cases found in:
- Issue: gpt-5 + knowledge retrieval context → "Unsupported data type" from Azure
  Root cause: DocumentPromptMessageContent not handled in _convert_prompt_messages_to_responses_input,
  causing empty content arrays to be sent to the Responses API.
"""

import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from dify_plugin.entities.model import ModelFeature, ModelPropertyKey
from dify_plugin.entities.model.llm import LLMUsage
from dify_plugin.entities.model.message import (
    DocumentPromptMessageContent,
    ImagePromptMessageContent,
    PromptMessageTool,
    SystemPromptMessage,
    TextPromptMessageContent,
    UserPromptMessage,
)
from dify_plugin.errors.model import InvokeBadRequestError

from models.constants import LLM_BASE_MODELS, uses_responses_api
from models.llm.llm import AzureOpenAILargeLanguageModel


def make_llm() -> AzureOpenAILargeLanguageModel:
    """Instantiate without calling __init__ (no credentials needed for unit tests)."""
    return object.__new__(AzureOpenAILargeLanguageModel)


class TestUsesResponsesApi(unittest.TestCase):
    def test_model_routing(self):
        """Preserve Responses API routing and its Chat Completions exceptions."""
        cases = (
            ("gpt-5", True),
            ("gpt-5-mini", True),
            ("gpt-5-nano", True),
            ("gpt-5.1", True),
            ("gpt-5.6-sol", True),
            ("gpt-5.6-terra", True),
            ("gpt-5.6-luna", True),
            ("gpt-6-astra", True),
            ("gpt-6.1-sol", True),
            ("gpt-6.1-terra", True),
            ("gpt-6.2-astra", True),
            ("gpt-6.2-sol", True),
            ("gpt-5-chat", False),
            ("gpt-4o", False),
            ("gpt-5-codex", True),
            ("gpt-5.1-codex", True),
            ("o1", False),
        )
        for model_name, expected in cases:
            with self.subTest(model=model_name):
                self.assertEqual(
                    AzureOpenAILargeLanguageModel._uses_responses_api(model_name),
                    expected,
                )

    def test_gpt55_metadata(self):
        model = next(
            model for model in LLM_BASE_MODELS if model.base_model_name == "gpt-5.5"
        )
        rules = {rule.name: rule for rule in model.entity.parameter_rules or []}

        self.assertEqual(
            model.entity.model_properties[ModelPropertyKey.CONTEXT_SIZE], 1050000
        )
        self.assertEqual(
            set(model.entity.features or []),
            {
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            },
        )
        self.assertEqual(
            rules["reasoning_effort"].options,
            ["none", "low", "medium", "high", "xhigh"],
        )
        self.assertEqual(rules["reasoning_effort"].default, "medium")
        self.assertEqual(rules["verbosity"].default, "medium")
        self.assertEqual(rules["max_completion_tokens"].max, 128000)
        self.assertEqual(model.entity.pricing.input, 5)
        self.assertEqual(model.entity.pricing.output, 30)


class TestGpt6Compatibility(unittest.TestCase):
    def setUp(self):
        self.llm = make_llm()

    def test_invoke_sampling_parameters(self):
        """Only send GPT-6 sampling parameters when reasoning is disabled."""
        for model_name in ("gpt-6-astra", "gpt-6.1-sol", "gpt-6.2-astra", "gpt-6.2-sol"):
            entity = next(model.entity for model in LLM_BASE_MODELS if model.base_model_name == model_name)
            rules = {rule.name: rule for rule in entity.parameter_rules}
            self.assertNotIn("none", rules["reasoning_effort"].options)
            self.assertNotIn("temperature", rules)
            self.assertNotIn("top_p", rules)

        for model_name in ("gpt-6-sol", "gpt-6-luna", "gpt-6.1-terra"):
            entity = next(model.entity for model in LLM_BASE_MODELS if model.base_model_name == model_name)
            rules = {rule.name: rule for rule in entity.parameter_rules}
            self.assertIn("none", rules["reasoning_effort"].options)
            self.assertIsNone(rules["temperature"].default)
            self.assertIn("top_p", rules)

        cases = (
            ("gpt-5", None, False, 0.7),
            ("gpt-5.5", "none", False, 0.7),
            ("gpt-6-astra", None, False, 0.7),
            ("gpt-6.1-sol", "medium", False, 0.7),
            ("gpt-6.2-astra", "medium", False, 0.7),
            ("gpt-6.2-sol", "medium", False, 0.7),
            ("gpt-6-sol", "medium", False, 0.7),
            ("gpt-6-sol", "none", True, 0.7),
            ("gpt-6-luna", "none", True, 0.7),
            ("gpt-6.1-terra", "none", True, 0.7),
            ("gpt-6-sol", "none", True, None),
            ("gpt-6-luna", "none", True, 0.0),
        )
        for model_name, reasoning_effort, supports_sampling, temperature in cases:
            with self.subTest(model=model_name, reasoning_effort=reasoning_effort, temperature=temperature):
                client = MagicMock()
                self.llm._create_client = MagicMock(return_value=client)
                self.llm._handle_responses_response = MagicMock(return_value="ok")
                parameters = {"temperature": temperature, "top_p": 0.9}
                if reasoning_effort is not None:
                    parameters["reasoning_effort"] = reasoning_effort
                self.llm._invoke(
                    model="deployment-name",
                    credentials={
                        "base_model_name": model_name,
                        "openai_api_base": "https://example.openai.azure.com/openai/v1",
                    },
                    prompt_messages=[UserPromptMessage(content="hello")],
                    model_parameters=parameters,
                    stream=False,
                )
                client.chat.completions.create.assert_not_called()
                client.responses.create.assert_called_once()
                kwargs = client.responses.create.call_args.kwargs
                self.assertEqual(kwargs["model"], "deployment-name")
                if supports_sampling:
                    if temperature is None:
                        self.assertNotIn("temperature", kwargs)
                    else:
                        self.assertEqual(kwargs["temperature"], temperature)
                    self.assertEqual(kwargs["top_p"], 0.9)
                    self.assertEqual(kwargs["reasoning"]["effort"], "none")
                else:
                    self.assertNotIn("temperature", kwargs)
                    self.assertNotIn("top_p", kwargs)

    def test_message_token_estimation(self):
        """Use the existing token estimator for GPT-6 instead of rejecting it as unsupported."""
        messages = [UserPromptMessage(content="hello")]
        expected = self.llm._num_tokens_from_messages({"base_model_name": "gpt-4o"}, messages)
        self.assertEqual(
            self.llm._num_tokens_from_messages({"base_model_name": "gpt-6-astra"}, messages),
            expected,
        )

    def test_image_token_estimation(self):
        """Prevent a missing GPT-6 branch from estimating image tokens as zero."""
        image_url = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"
        self.assertEqual(
            self.llm._num_tokens_from_images(
                "gpt-6-astra", [{"url": image_url, "detail": "high"}]
            ),
            255,
        )

    def test_gpt62_rejects_reasoning_effort_none(self):
        """GPT-6.2 rejects reasoning_effort=none (explicit allowlist, not a gpt-6+ check)."""
        for model_name in ("gpt-6-astra", "gpt-6.1-sol", "gpt-6.2-astra", "gpt-6.2-sol"):
            with self.subTest(model=model_name):
                client = MagicMock()
                self.llm._create_client = MagicMock(return_value=client)
                with self.assertRaises(InvokeBadRequestError):
                    self.llm._invoke(
                        model="deployment-name",
                        credentials={
                            "base_model_name": model_name,
                            "openai_api_base": "https://example.openai.azure.com/openai/v1",
                        },
                        prompt_messages=[UserPromptMessage(content="hello")],
                        model_parameters={"reasoning_effort": "none"},
                        stream=False,
                    )
                client.responses.create.assert_not_called()
                client.chat.completions.create.assert_not_called()

    def test_gpt62_allows_reasoning_effort_medium(self):
        """GPT-6.2 accepts a supported reasoning effort and forwards it to Responses."""
        client = MagicMock()
        self.llm._create_client = MagicMock(return_value=client)
        self.llm._handle_responses_response = MagicMock(return_value="ok")
        self.llm._invoke(
            model="deployment-name",
            credentials={
                "base_model_name": "gpt-6.2-sol",
                "openai_api_base": "https://example.openai.azure.com/openai/v1",
            },
            prompt_messages=[UserPromptMessage(content="hello")],
            model_parameters={"reasoning_effort": "medium"},
            stream=False,
        )
        kwargs = client.responses.create.call_args.kwargs
        self.assertEqual(kwargs["reasoning"]["effort"], "medium")


class TestWebSearchParameterRules(unittest.TestCase):
    def test_web_search_rules_added_to_responses_models_only(self):
        for model in LLM_BASE_MODELS:
            rule_names = {rule.name for rule in model.entity.parameter_rules or []}
            has_web_search_rules = "enable_web_search" in rule_names
            if uses_responses_api(model.base_model_name):
                self.assertTrue(
                    has_web_search_rules,
                    f"Expected web search rules for {model.base_model_name}",
                )
            else:
                self.assertFalse(
                    has_web_search_rules,
                    f"Did not expect web search rules for {model.base_model_name}",
                )


class TestConvertPromptMessagesToResponsesInput(unittest.TestCase):
    def setUp(self):
        self.llm = make_llm()

    # ------------------------------------------------------------------
    # Basic message conversion
    # ------------------------------------------------------------------

    def test_system_message_becomes_developer_role(self):
        messages = [SystemPromptMessage(content="You are helpful.")]
        result = self.llm._convert_prompt_messages_to_responses_input(messages)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["role"], "developer")
        self.assertEqual(result[0]["content"], "You are helpful.")

    def test_system_text_content_item_becomes_input_text(self):
        """System prompt multimodal text should use Responses API input_text."""
        messages = [
            SystemPromptMessage(
                content=[TextPromptMessageContent(data="Context from retrieval")]
            )
        ]
        result = self.llm._convert_prompt_messages_to_responses_input(messages)

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["role"], "developer")
        content = result[0]["content"]
        self.assertIsInstance(content, list)
        self.assertEqual(content[0]["type"], "input_text")
        self.assertEqual(content[0]["text"], "Context from retrieval")

    def test_user_string_message(self):
        messages = [UserPromptMessage(content="Hello")]
        result = self.llm._convert_prompt_messages_to_responses_input(messages)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["role"], "user")
        self.assertEqual(result[0]["content"], "Hello")

    def test_text_content_item_becomes_input_text(self):
        messages = [
            UserPromptMessage(content=[TextPromptMessageContent(data="User question")])
        ]
        result = self.llm._convert_prompt_messages_to_responses_input(messages)
        self.assertEqual(len(result), 1)
        content = result[0]["content"]
        self.assertIsInstance(content, list)
        self.assertEqual(content[0]["type"], "input_text")
        self.assertEqual(content[0]["text"], "User question")

    # ------------------------------------------------------------------
    # Regression: DOCUMENT content type (knowledge retrieval context)
    # ------------------------------------------------------------------

    def test_document_only_message_does_not_produce_empty_content_array(self):
        """
        Regression test for "Bad Request Error, Unsupported data type".

        When Dify passes knowledge retrieval context as DocumentPromptMessageContent,
        and no other content types are present, the old code produced:
            {"role": "user", "content": []}
        which Azure Responses API rejects with "Unsupported data type".

        After the fix, messages with no processable content are either skipped
        or the document is included via input_file.
        """
        doc = DocumentPromptMessageContent(
            url="https://example.com/context.pdf",
            mime_type="application/pdf",
            format="pdf",
        )
        messages = [
            SystemPromptMessage(content="Context from knowledge retrieval."),
            UserPromptMessage(content=[doc]),
        ]
        result = self.llm._convert_prompt_messages_to_responses_input(messages)

        # Must NOT produce {"role": "user", "content": []}
        user_msgs = [m for m in result if isinstance(m, dict) and m.get("role") == "user"]
        for msg in user_msgs:
            content = msg.get("content")
            if isinstance(content, list):
                self.assertNotEqual(
                    content,
                    [],
                    "Empty content array causes 'Unsupported data type' in Azure Responses API",
                )

    def test_document_with_base64_data_is_included(self):
        """DOCUMENT content with base64 data should produce an input_file item."""
        doc = DocumentPromptMessageContent(
            base64_data="SGVsbG8=",
            mime_type="application/pdf",
            format="pdf",
            filename="context.pdf",
        )
        messages = [UserPromptMessage(content=[doc])]
        result = self.llm._convert_prompt_messages_to_responses_input(messages)

        user_msgs = [m for m in result if isinstance(m, dict) and m.get("role") == "user"]
        self.assertGreater(len(user_msgs), 0, "Message with DOCUMENT content should be included")
        content = user_msgs[0]["content"]
        self.assertIsInstance(content, list)
        self.assertGreater(len(content), 0)
        file_items = [c for c in content if c.get("type") == "input_file"]
        self.assertGreater(len(file_items), 0, "DOCUMENT should be converted to input_file")

    def test_document_with_url_is_included(self):
        """DOCUMENT content with URL should produce an input_file item with file_url."""
        doc = DocumentPromptMessageContent(
            url="https://example.com/doc.pdf",
            mime_type="application/pdf",
            format="pdf",
        )
        messages = [UserPromptMessage(content=[doc])]
        result = self.llm._convert_prompt_messages_to_responses_input(messages)

        user_msgs = [m for m in result if isinstance(m, dict) and m.get("role") == "user"]
        self.assertGreater(len(user_msgs), 0)
        content = user_msgs[0]["content"]
        file_items = [c for c in content if c.get("type") == "input_file"]
        self.assertGreater(len(file_items), 0)
        self.assertEqual(file_items[0].get("file_url"), "https://example.com/doc.pdf")

    def test_mixed_text_and_document_preserves_text(self):
        """Mixed TEXT + DOCUMENT content should keep the text and include the document."""
        doc = DocumentPromptMessageContent(
            url="https://example.com/doc.pdf",
            mime_type="application/pdf",
            format="pdf",
        )
        messages = [
            UserPromptMessage(
                content=[
                    TextPromptMessageContent(data="User question here"),
                    doc,
                ]
            )
        ]
        result = self.llm._convert_prompt_messages_to_responses_input(messages)

        user_msgs = [m for m in result if isinstance(m, dict) and m.get("role") == "user"]
        self.assertEqual(len(user_msgs), 1)
        content = user_msgs[0]["content"]
        self.assertIsInstance(content, list)

        text_items = [c for c in content if c.get("type") == "input_text"]
        self.assertEqual(len(text_items), 1)
        self.assertEqual(text_items[0]["text"], "User question here")

    def test_image_content_item_becomes_input_image(self):
        """Existing IMAGE handling should still work."""
        img = ImagePromptMessageContent(
            url="https://example.com/image.png",
            mime_type="image/png",
            format="png",
        )
        messages = [UserPromptMessage(content=[img])]
        result = self.llm._convert_prompt_messages_to_responses_input(messages)

        user_msgs = [m for m in result if isinstance(m, dict) and m.get("role") == "user"]
        self.assertEqual(len(user_msgs), 1)
        image_items = [c for c in user_msgs[0]["content"] if c.get("type") == "input_image"]
        self.assertGreater(len(image_items), 0)

    def test_knowledge_retrieval_full_flow(self):
        """
        Simulates the exact scenario reported:
        - SystemPromptMessage with formatted knowledge retrieval context ({{#context#}} rendered)
        - UserPromptMessage with the user's question

        Both messages should appear in the result with non-empty content.
        """
        system_with_context = (
            "You are a helpful assistant.\n\n"
            "Context:\n"
            "[1] Source: knowledge_base\nContent: Some knowledge content...\n\n"
            "[2] Source: knowledge_base\nContent: More knowledge content..."
        )
        messages = [
            SystemPromptMessage(content=system_with_context),
            UserPromptMessage(content="What is X?"),
        ]
        result = self.llm._convert_prompt_messages_to_responses_input(messages)

        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]["role"], "developer")
        self.assertIn("knowledge", result[0]["content"])
        self.assertEqual(result[1]["role"], "user")
        self.assertEqual(result[1]["content"], "What is X?")


class TestWebSearchConfiguration(unittest.TestCase):
    def test_extract_web_search_configuration(self):
        params = {
            "enable_web_search": True,
            "web_search_user_country": "jp",
            "web_search_allowed_domains": "https://example.com/path\nfoo.bar,EXAMPLE.com",
            "web_search_include_sources": True,
        }

        tool, include_sources = (
            AzureOpenAILargeLanguageModel._extract_web_search_configuration(params)
        )

        self.assertTrue(include_sources)
        self.assertEqual(tool["type"], "web_search")
        self.assertEqual(tool["user_location"]["country"], "JP")
        self.assertEqual(
            tool["filters"]["allowed_domains"],
            ["example.com", "foo.bar"],
        )
        self.assertEqual(params, {})

    def test_invalid_country_raises(self):
        with self.assertRaises(ValueError):
            AzureOpenAILargeLanguageModel._extract_web_search_configuration(
                {
                    "enable_web_search": True,
                    "web_search_user_country": "JPN",
                }
            )


class TestResponsesPayloadWithWebSearch(unittest.TestCase):
    def setUp(self):
        self.llm = make_llm()
        self.llm._get_base_model_name = MagicMock(return_value="gpt-5")
        self.mock_client = MagicMock()
        self.mock_response = MagicMock()
        self.mock_client.responses.create.return_value = self.mock_response
        self.llm._create_client = MagicMock(return_value=self.mock_client)
        self.llm._handle_responses_response = MagicMock(return_value="ok")
        self.llm._handle_responses_stream_response = MagicMock(return_value=iter(()))

    def _invoke(self, model_parameters: dict, tools=None):
        prompt_messages = [UserPromptMessage(content="hello")]
        return self.llm._chat_generate_with_responses(
            model="deployment-name",
            credentials={
                "base_model_name": "gpt-5",
                # Versionless v1 surface: always Responses-capable.
                "openai_api_base": "https://example.openai.azure.com/openai/v1",
            },
            prompt_messages=prompt_messages,
            model_parameters=model_parameters,
            tools=tools,
            stream=False,
        )

    def test_function_tools_only_keeps_existing_behavior(self):
        tool = PromptMessageTool(
            name="tool_a",
            description="tool a",
            parameters={"type": "object", "properties": {}},
        )
        self._invoke({}, tools=[tool])

        kwargs = self.mock_client.responses.create.call_args.kwargs
        self.assertEqual(kwargs["tools"][0]["type"], "function")
        self.assertEqual(kwargs["tools"][0]["name"], "tool_a")
        self.assertEqual(kwargs["tool_choice"], "auto")

    def test_web_search_only(self):
        self._invoke(
            {
                "enable_web_search": True,
            }
        )

        kwargs = self.mock_client.responses.create.call_args.kwargs
        self.assertEqual(kwargs["tools"], [{"type": "web_search"}])
        self.assertEqual(kwargs["tool_choice"], "auto")

    def test_web_search_and_function_tools_are_merged(self):
        tool = PromptMessageTool(
            name="tool_a",
            description="tool a",
            parameters={"type": "object", "properties": {}},
        )
        self._invoke(
            {
                "enable_web_search": True,
            },
            tools=[tool],
        )

        kwargs = self.mock_client.responses.create.call_args.kwargs
        self.assertEqual(len(kwargs["tools"]), 2)
        self.assertEqual(kwargs["tools"][0]["type"], "function")
        self.assertEqual(kwargs["tools"][1]["type"], "web_search")

    def test_web_search_country_domains_and_include(self):
        self._invoke(
            {
                "enable_web_search": True,
                "web_search_user_country": "us",
                "web_search_allowed_domains": "a.com, https://b.com/path",
                "web_search_include_sources": True,
            }
        )

        kwargs = self.mock_client.responses.create.call_args.kwargs
        web_search_tool = kwargs["tools"][0]
        self.assertEqual(web_search_tool["user_location"]["country"], "US")
        self.assertEqual(web_search_tool["filters"]["allowed_domains"], ["a.com", "b.com"])
        self.assertEqual(kwargs["include"], ["web_search_call.action.sources"])

    def test_invalid_country_raises(self):
        with self.assertRaises(ValueError):
            self._invoke(
                {
                    "enable_web_search": True,
                    "web_search_user_country": "usa",
                }
            )


class TestResponsesUsageCalculation(unittest.TestCase):
    """Regression for issue #3322: SDK 0.9.0 _calc_response_usage rejects detail kwargs."""

    def test_handle_responses_response_uses_four_arg_calc_usage(self):
        llm = make_llm()
        mock_usage = MagicMock()
        mock_usage.input_tokens = 10
        mock_usage.output_tokens = 5
        mock_usage.prompt_tokens_details = MagicMock(cached_tokens=2)

        message_item = MagicMock(type="message", content="hello")
        response = MagicMock(output=[message_item], usage=mock_usage, id="resp-1")

        llm._calc_response_usage = MagicMock(
            return_value=LLMUsage(
                prompt_tokens=10,
                prompt_unit_price=0,
                prompt_price_unit=0,
                prompt_price=0,
                completion_tokens=5,
                completion_unit_price=0,
                completion_price_unit=0,
                completion_price=0,
                total_tokens=15,
                total_price=0,
                currency="USD",
                latency=0,
            )
        )

        llm._handle_responses_response(
            model="gpt-5",
            credentials={},
            response=response,
            prompt_messages=[UserPromptMessage(content="hi")],
        )

        llm._calc_response_usage.assert_called_once_with("gpt-5", {}, 10, 5)


if __name__ == "__main__":
    unittest.main()
