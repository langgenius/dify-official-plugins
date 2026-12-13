import base64
import dataclasses
import time
from decimal import Decimal
from unittest.mock import Mock, patch

import pytest
from dify_plugin.entities.model.llm import LLMUsage
from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    AudioPromptMessageContent,
    DocumentPromptMessageContent,
    ImagePromptMessageContent,
    MultiModalPromptMessageContent,
    PromptMessageContent,
    PromptMessageTool,
    SystemPromptMessage,
    TextPromptMessageContent,
    ToolPromptMessage,
    UserPromptMessage,
    VideoPromptMessageContent,
)
from dify_plugin.errors.model import InvokeBadRequestError
from google.genai import types
from models.llm.file_parts import (
    FILE_DOWNLOAD_TIMEOUT_SECONDS,
    GeminiFileMode,
    GeminiFilePartFactory,
)
from models.llm.llm import DEFAULT_THOUGHT_SIGNATURE, GoogleLargeLanguageModel


@dataclasses.dataclass(frozen=True)
class ContentCase:
    message: PromptMessageContent
    expected: types.Part


class MemoryFileCache:
    def __init__(self):
        self._values = {}

    def exists(self, key):
        return key in self._values

    def get(self, key):
        return self._values.get(key)

    def setex(self, key, expires_in_seconds, value):
        del expires_in_seconds
        self._values[key] = value


class TestContentConversion:
    """Test suite for content conversion following the original test design philosophy"""

    def setup_method(self):
        """Setup test fixtures"""
        self.llm = GoogleLargeLanguageModel([])
        self.mock_config = types.GenerateContentConfig()

        # Setup mock client for file uploads
        self.mock_client = Mock()
        self.mock_file = Mock()
        self.mock_file.uri = "gs://test-bucket/test-file"
        self.mock_file.mime_type = "image/jpeg"
        self.mock_file.state.name = "ACTIVE"
        self.mock_client.files.upload.return_value = self.mock_file
        self.mock_client.files.get.return_value = self.mock_file

    def test_text_content(self):
        """Test that TextPromptMessageContent is converted to text Part"""
        message = UserPromptMessage(
            content=[TextPromptMessageContent(data="Test text content")]
        )

        contents = self.llm._build_gemini_contents(
            prompt_messages=[message],
            genai_client=self.mock_client,
            config=self.mock_config,
        )

        assert len(contents) == 1
        assert contents[0].role == "user"
        assert len(contents[0].parts) == 1
        assert contents[0].parts[0].text == "Test text content"
        assert contents[0].parts[0] == types.Part.from_text(text="Test text content")

    def test_multimodal_contents_with_url(self):
        """Test multimodal content types with URLs"""
        # Using localhost URLs that would be typical in a Dify deployment
        cases = [
            ContentCase(
                message=ImagePromptMessageContent(
                    format="jpeg",
                    url="http://localhost:5001/files/images/test.jpg",
                    mime_type="image/jpeg",
                ),
                expected=types.Part.from_uri(
                    file_uri="gs://test-bucket/test-file", mime_type="image/jpeg"
                ),
            ),
            ContentCase(
                message=AudioPromptMessageContent(
                    format="mp3",
                    url="http://localhost:5001/files/audio/test.mp3",
                    mime_type="audio/mpeg",
                ),
                expected=types.Part.from_uri(
                    file_uri="gs://test-bucket/test-file", mime_type="audio/mpeg"
                ),
            ),
            ContentCase(
                message=VideoPromptMessageContent(
                    format="mp4",
                    url="http://localhost:5001/files/video/test.mp4",
                    mime_type="video/mp4",
                ),
                expected=types.Part.from_uri(
                    file_uri="gs://test-bucket/test-file", mime_type="video/mp4"
                ),
            ),
            ContentCase(
                message=DocumentPromptMessageContent(
                    format="pdf",
                    url="http://localhost:5001/files/documents/test.pdf",
                    mime_type="application/pdf",
                ),
                expected=types.Part.from_uri(
                    file_uri="gs://test-bucket/test-file", mime_type="application/pdf"
                ),
            ),
        ]

        for idx, c in enumerate(cases):
            # Update mock for correct mime type
            self.mock_file.mime_type = c.message.mime_type

            with (
                patch("tempfile.NamedTemporaryFile"),
                patch("os.unlink"),
                patch("requests.get") as mock_get,
                patch.object(GeminiFilePartFactory, "_validate_download_host"),
            ):
                mock_response = Mock()
                mock_response.content = b"test content"
                mock_response.status_code = 200
                mock_response.raise_for_status = Mock()
                mock_get.return_value = mock_response

                user_message = UserPromptMessage(content=[c.message])
                contents = self.llm._build_gemini_contents(
                    prompt_messages=[user_message],
                    genai_client=self.mock_client,
                    config=self.mock_config,
                    file_server_url_prefix="http://localhost:5001",
                )

                assert len(contents) == 1, (
                    f"Test case {idx + 1} failed, type: {type(c.message)}"
                )
                assert contents[0].role in ["user"]
                assert len(contents[0].parts) == 1
                assert (
                    contents[0].parts[0].file_data.file_uri
                    == c.expected.file_data.file_uri
                )
                assert (
                    contents[0].parts[0].file_data.mime_type
                    == c.expected.file_data.mime_type
                )

    def test_multimodal_contents_with_base64(self):
        """Test multimodal content types with base64 data"""
        binary_data = b"Test base64"
        base64_data = base64.b64encode(binary_data).decode()

        cases = [
            ContentCase(
                message=ImagePromptMessageContent(
                    format="jpeg", base64_data=base64_data, mime_type="image/jpeg"
                ),
                expected=types.Part.from_uri(
                    file_uri="gs://test-bucket/test-file", mime_type="image/jpeg"
                ),
            ),
            ContentCase(
                message=AudioPromptMessageContent(
                    format="mp3", base64_data=base64_data, mime_type="audio/mpeg"
                ),
                expected=types.Part.from_uri(
                    file_uri="gs://test-bucket/test-file", mime_type="audio/mpeg"
                ),
            ),
            ContentCase(
                message=VideoPromptMessageContent(
                    format="mp4", base64_data=base64_data, mime_type="video/mp4"
                ),
                expected=types.Part.from_uri(
                    file_uri="gs://test-bucket/test-file", mime_type="video/mp4"
                ),
            ),
            ContentCase(
                message=DocumentPromptMessageContent(
                    format="pdf", base64_data=base64_data, mime_type="application/pdf"
                ),
                expected=types.Part.from_uri(
                    file_uri="gs://test-bucket/test-file", mime_type="application/pdf"
                ),
            ),
        ]

        for idx, c in enumerate(cases, start=1):
            # Update mock for correct mime type
            self.mock_file.mime_type = c.message.mime_type

            with patch("tempfile.NamedTemporaryFile"), patch("os.unlink"):
                user_message = UserPromptMessage(content=[c.message])
                contents = self.llm._build_gemini_contents(
                    prompt_messages=[user_message],
                    genai_client=self.mock_client,
                    config=self.mock_config,
                )

                assert len(contents) == 1, (
                    f"Test case {idx} failed, type: {type(c.message)}"
                )
                assert contents[0].role == "user"
                assert len(contents[0].parts) == 1
                # After upload, content becomes a file URI part
                assert (
                    contents[0].parts[0].file_data.file_uri
                    == c.expected.file_data.file_uri
                )
                assert (
                    contents[0].parts[0].file_data.mime_type
                    == c.expected.file_data.mime_type
                )

    def test_mixed_content_types(self):
        """Test message with mixed text and multimodal content"""
        binary_data = b"Test image"
        base64_data = base64.b64encode(binary_data).decode()

        user_message = UserPromptMessage(
            content=[
                TextPromptMessageContent(data="Look at this image:"),
                ImagePromptMessageContent(
                    format="png", base64_data=base64_data, mime_type="image/png"
                ),
                TextPromptMessageContent(data="What do you see?"),
            ]
        )

        self.mock_file.mime_type = "image/png"

        with patch("tempfile.NamedTemporaryFile"), patch("os.unlink"):
            contents = self.llm._build_gemini_contents(
                prompt_messages=[user_message],
                genai_client=self.mock_client,
                config=self.mock_config,
            )

        assert len(contents) == 1
        assert contents[0].role == "user"
        assert len(contents[0].parts) == 3
        assert contents[0].parts[0].text == "Look at this image:"
        assert contents[0].parts[1].file_data.file_uri == "gs://test-bucket/test-file"
        assert contents[0].parts[2].text == "What do you see?"

    def test_inline_file_mode_embeds_file_without_uploading(self):
        binary_data = b"inline image"
        base64_data = base64.b64encode(binary_data).decode()
        user_message = UserPromptMessage(
            content=[
                TextPromptMessageContent(data="Look at this image:"),
                ImagePromptMessageContent(
                    format="png", base64_data=base64_data, mime_type="image/png"
                ),
            ]
        )

        contents = self.llm._build_gemini_contents(
            prompt_messages=[user_message],
            genai_client=self.mock_client,
            config=self.mock_config,
            model_parameters={"use_inline_file": True},
        )

        assert len(contents) == 1
        assert len(contents[0].parts) == 2
        assert contents[0].parts[1].inline_data.mime_type == "image/png"
        assert contents[0].parts[1].inline_data.data == binary_data
        assert not contents[0].parts[1].file_data
        self.mock_client.files.upload.assert_not_called()

    def test_invalid_message_type(self):
        """Test that invalid message types raise appropriate errors"""
        # Create a mock invalid message type
        invalid_message = Mock(spec=[])
        invalid_message.content = "test"

        with pytest.raises(ValueError, match="Unknown message type"):
            self.llm._format_message_to_gemini_content(
                message=invalid_message,
                genai_client=self.mock_client,
                config=self.mock_config,
            )

    def test_file_upload_with_caching(self):
        """Test that file uploads are cached properly"""
        binary_data = b"Test data for caching"
        base64_data = base64.b64encode(binary_data).decode()

        message_content = ImagePromptMessageContent(
            format="jpeg", base64_data=base64_data, mime_type="image/jpeg"
        )

        file_factory = GeminiFilePartFactory(
            genai_client=self.mock_client,
            file_server_url_prefix=None,
            cache=MemoryFileCache(),
            mode=GeminiFileMode.FILES_API,
        )

        with patch("tempfile.NamedTemporaryFile"), patch("os.unlink"):
            payload = file_factory.read_payload(message_content)
            uploaded1 = file_factory.upload_payload(payload)
            uploaded2 = file_factory.upload_payload(payload)

            assert uploaded1.uri == uploaded2.uri == "gs://test-bucket/test-file"
            assert uploaded1.mime_type == uploaded2.mime_type == "image/jpeg"
            assert self.mock_client.files.upload.call_count == 1

    def test_file_url_with_prefix(self):
        """Test file URL handling with server prefix"""
        message_content = DocumentPromptMessageContent(
            format="pdf", url="/files/doc.pdf", mime_type="application/pdf"
        )

        self.mock_file.mime_type = "application/pdf"
        file_factory = GeminiFilePartFactory(
            genai_client=self.mock_client,
            file_server_url_prefix="https://api.example.com",
            cache=MemoryFileCache(),
            mode=GeminiFileMode.FILES_API,
        )

        with (
            patch("tempfile.NamedTemporaryFile"),
            patch("os.unlink"),
            patch("requests.get") as mock_get,
            patch.object(GeminiFilePartFactory, "_validate_download_host"),
        ):
            mock_response = Mock()
            mock_response.content = b"PDF content"
            mock_response.status_code = 200
            mock_response.raise_for_status = Mock()
            mock_get.return_value = mock_response

            payload = file_factory.read_payload(message_content)
            uploaded = file_factory.upload_payload(payload)

            # Check that the URL was constructed correctly
            mock_get.assert_called_once_with(
                "https://api.example.com/files/doc.pdf",
                timeout=FILE_DOWNLOAD_TIMEOUT_SECONDS,
                stream=True,
                allow_redirects=False,
            )
            assert uploaded.uri == "gs://test-bucket/test-file"
            assert uploaded.mime_type == "application/pdf"

    def test_absolute_file_url_ignores_prefix(self):
        message_content = DocumentPromptMessageContent(
            format="pdf",
            url="https://files.example.com/files/doc.pdf",
            mime_type="application/pdf",
        )
        self.mock_file.mime_type = "application/pdf"
        file_factory = GeminiFilePartFactory(
            genai_client=self.mock_client,
            file_server_url_prefix="https://api.example.com",
            cache=MemoryFileCache(),
            mode=GeminiFileMode.FILES_API,
        )

        with (
            patch("tempfile.NamedTemporaryFile"),
            patch("os.unlink"),
            patch("requests.get") as mock_get,
            patch.object(GeminiFilePartFactory, "_validate_download_host"),
        ):
            mock_response = Mock()
            mock_response.content = b"PDF content"
            mock_response.status_code = 200
            mock_response.raise_for_status = Mock()
            mock_get.return_value = mock_response

            payload = file_factory.read_payload(message_content)
            uploaded = file_factory.upload_payload(payload)

        mock_get.assert_called_once_with(
            "https://files.example.com/files/doc.pdf",
            timeout=FILE_DOWNLOAD_TIMEOUT_SECONDS,
            stream=True,
            allow_redirects=False,
        )
        assert uploaded.uri == "gs://test-bucket/test-file"
        assert uploaded.mime_type == "application/pdf"

    def test_invalid_url_without_prefix(self):
        """Test that invalid URLs without proper prefix raise errors"""
        message_content = ImagePromptMessageContent(
            format="jpeg", url="/relative/path/image.jpg", mime_type="image/jpeg"
        )
        file_factory = GeminiFilePartFactory(
            genai_client=self.mock_client,
            file_server_url_prefix=None,
            cache=MemoryFileCache(),
            mode=GeminiFileMode.FILES_API,
        )

        with pytest.raises(ValueError, match="Set FILES_URL env first!"):
            file_factory.read_payload(message_content)


def test_file_url():
    credentials = {"file_url": "http://127.0.0.1/static/"}
    message_content = MultiModalPromptMessageContent(
        format="png",
        mime_type="image/png",
        url="http://127.0.0.1:5001/files/foo/bar.png",
    )
    file_url = f"{credentials['file_url'].rstrip('/')}/files{message_content.url.split('/files')[-1]}"
    assert file_url == "http://127.0.0.1/static/files/foo/bar.png"


def test_json_schema_uses_json_schema_config_field():
    config = types.GenerateContentConfig()
    GoogleLargeLanguageModel._set_chat_parameters(
        config=config,
        model_parameters={
            "json_schema": '{"type":"object","additionalProperties":false}'
        },
    )

    assert config.response_json_schema == {
        "type": "object",
        "additionalProperties": False,
    }
    assert config.response_schema is None


class TestBuildGeminiContents:
    """Test suite for the _build_gemini_contents method"""

    def setup_method(self):
        """Setup test fixtures"""
        self.llm = GoogleLargeLanguageModel([])
        self.mock_client = None  # Will be mocked in tests that need it
        self.mock_config = types.GenerateContentConfig()

    def test_simple_user_message(self):
        """Test conversion of a simple user message"""
        messages = [UserPromptMessage(content="Hello, how are you?")]

        contents = self.llm._build_gemini_contents(
            prompt_messages=messages,
            genai_client=self.mock_client,
            config=self.mock_config,
        )

        assert len(contents) == 1
        assert contents[0].role == "user"
        assert len(contents[0].parts) == 1
        assert contents[0].parts[0].text == "Hello, how are you?"

    def test_assistant_message_with_text(self):
        """Test conversion of assistant message with text content"""
        messages = [AssistantPromptMessage(content="I'm doing well, thank you!")]

        contents = self.llm._build_gemini_contents(
            prompt_messages=messages,
            genai_client=self.mock_client,
            config=self.mock_config,
        )

        assert len(contents) == 1
        assert contents[0].role == "model"
        assert len(contents[0].parts) == 1
        assert contents[0].parts[0].text == "I'm doing well, thank you!"

    def test_assistant_message_with_thinking_tags(self):
        """Test that thinking tags are properly removed from assistant messages"""
        messages = [
            AssistantPromptMessage(
                content="<think>This is internal thinking that should be removed</think>This is the actual response"
            )
        ]

        contents = self.llm._build_gemini_contents(
            prompt_messages=messages,
            genai_client=self.mock_client,
            config=self.mock_config,
        )

        assert len(contents) == 1
        assert contents[0].role == "model"
        assert len(contents[0].parts) == 1
        assert contents[0].parts[0].text == "This is the actual response"

    @pytest.mark.parametrize(
        ("blocks", "visible"),
        [
            (
                ["<thi", "nk>Summary", "</th", "ink> ", "", "First", " second"],
                ["First", " second"],
            ),
            (
                ["<think>Summary</think> Answer", "<think>literal</think>"],
                ["Answer", "<think>literal</think>"],
            ),
            (
                ["Before ", "<think>literal</think>"],
                ["Before ", "<think>literal</think>"],
            ),
            (["<think>Unclosed literal"], ["<think>Unclosed literal"]),
            (["", "Ordinary", " text"], ["Ordinary", " text"]),
            (["<think>Summary", "</think>"], []),
        ],
    )
    def test_assistant_thinking_prefix_across_blocks(self, blocks, visible):
        message = AssistantPromptMessage(
            content=[TextPromptMessageContent(data=block) for block in blocks]
        )
        contents = self.llm._build_gemini_contents(
            [message], self.mock_client, self.mock_config
        )
        expected = [
            types.Part(text=text, thought_signature=DEFAULT_THOUGHT_SIGNATURE)
            for text in visible
        ]
        assert contents == (
            [types.Content(role="model", parts=expected)] if expected else []
        )
        assert [block.data for block in message.content] == blocks

    @pytest.mark.parametrize("message_type", [UserPromptMessage, SystemPromptMessage])
    def test_non_assistant_thinking_tags_are_literal(self, message_type):
        message = message_type(
            content=[TextPromptMessageContent(data="<think>literal</think>")]
        )
        contents = self.llm._build_gemini_contents(
            [message], self.mock_client, self.mock_config
        )
        assert contents == [
            types.Content(
                role="user", parts=[types.Part(text="<think>literal</think>")]
            )
        ]

    def test_thinking_replay_preserves_interleaved_media(self):
        first_image = types.Part.from_bytes(
            data=b"first test image", mime_type="image/png"
        )
        second_image = types.Part.from_bytes(
            data=b"second test image", mime_type="image/png"
        )
        visible = [
            first_image,
            types.Part(text="First"),
            second_image,
            types.Part(text=" second"),
            types.Part(text="<think>literal</think>"),
        ]
        message = self.llm._parse_parts(
            [types.Part(thought=True, text="Summary"), *visible]
        )
        contents = self.llm._build_gemini_contents(
            [message],
            self.mock_client,
            self.mock_config,
            model_parameters={"use_inline_file": True},
        )
        expected = [
            part.model_copy(update={"thought_signature": DEFAULT_THOUGHT_SIGNATURE})
            for part in visible
        ]
        assert contents == [types.Content(role="model", parts=expected)]

    @pytest.mark.parametrize(
        ("prefix", "literal", "visible_prefix"),
        [
            ("<think>Summary</think>", "  Visible", ""),
            ("", "<think>literal</think>", ""),
            ("<thi", "nk>literal</think>", "<thi"),
        ],
    )
    def test_media_separates_text_prefix_and_literal_markers(
        self, prefix, literal, visible_prefix
    ):
        image = ImagePromptMessageContent(
            format="png",
            base64_data=base64.b64encode(b"test image").decode(),
            mime_type="image/png",
        )
        message = AssistantPromptMessage(
            content=[
                TextPromptMessageContent(data=prefix),
                image,
                TextPromptMessageContent(data=literal),
            ]
        )
        parts = self.llm._build_gemini_contents(
            [message],
            self.mock_client,
            self.mock_config,
            model_parameters={"use_inline_file": True},
        )[0].parts
        expected = [types.Part(text=visible_prefix)] if visible_prefix else []
        expected.extend(
            [
                types.Part.from_bytes(data=b"test image", mime_type="image/png"),
                types.Part(text=literal),
            ]
        )
        assert parts == [
            part.model_copy(update={"thought_signature": DEFAULT_THOUGHT_SIGNATURE})
            for part in expected
        ]

    def test_system_message_as_instruction(self):
        """Test that system messages with string content are set as system instruction"""
        messages = [
            SystemPromptMessage(content="You are a helpful assistant"),
            UserPromptMessage(content="Hello"),
        ]

        contents = self.llm._build_gemini_contents(
            prompt_messages=messages,
            genai_client=self.mock_client,
            config=self.mock_config,
        )

        # System message should set config.system_instruction, not appear in contents
        assert self.mock_config.system_instruction == "You are a helpful assistant"
        assert len(contents) == 1
        assert contents[0].role == "user"
        assert contents[0].parts[0].text == "Hello"

    def test_system_message_with_text_parts_as_instruction(self):
        """Test that text-only system message parts stay system instructions"""
        messages = [
            SystemPromptMessage(
                content=[
                    TextPromptMessageContent(data="You are a helpful assistant."),
                    TextPromptMessageContent(data="Keep answers concise."),
                ]
            ),
            UserPromptMessage(content="Hello"),
        ]

        contents = self.llm._build_gemini_contents(
            prompt_messages=messages,
            genai_client=self.mock_client,
            config=self.mock_config,
        )

        assert [part.text for part in self.mock_config.system_instruction.parts] == [
            "You are a helpful assistant.",
            "Keep answers concise.",
        ]
        assert len(contents) == 1
        assert contents[0].role == "user"
        assert contents[0].parts[0].text == "Hello"

    def test_image_model_keeps_text_system_parts_as_user_content(self):
        mock_client = Mock()

        with (
            patch("models.llm.llm.genai.Client", return_value=mock_client),
            patch.object(self.llm, "_handle_generate_response"),
        ):
            self.llm._generate(
                model="gemini-2.5-flash-image",
                credentials={"google_api_key": "test-key"},
                prompt_messages=[
                    SystemPromptMessage(
                        content=[
                            TextPromptMessageContent(data="Keep the subject centered.")
                        ]
                    ),
                    UserPromptMessage(content="Draw a red fox."),
                ],
                model_parameters={},
                stream=False,
            )

        request = mock_client.models.generate_content.call_args.kwargs
        assert request["config"].system_instruction is None
        assert [part.text for part in request["contents"][0].parts] == [
            "Keep the subject centered.",
            "Draw a red fox.",
        ]

    @pytest.mark.parametrize(
        "model",
        [
            "gemini-4-argon",
            "gemini-3.8-flash",
            "gemini-3.7-flash",
            "gemini-3.6-flash",
            "gemini-3.5-flash-lite",
        ],
    )
    def test_new_models_drop_deprecated_sampling_parameters(self, model):
        mock_client = Mock()
        parameters = {
            "temperature": 0,
            "top_p": 0.9,
            "top_k": 40,
            "thinking_budget": 128,
            "thinking_mode": False,
        }

        with (
            patch("models.llm.llm.genai.Client", return_value=mock_client),
            patch.object(self.llm, "_handle_generate_response"),
        ):
            self.llm._generate(
                model=model,
                credentials={"google_api_key": "test-key"},
                prompt_messages=[UserPromptMessage(content="Hello")],
                model_parameters=parameters,
                stream=False,
            )

        config = mock_client.models.generate_content.call_args.kwargs["config"]
        assert config.temperature is None
        assert config.top_p is None
        assert config.top_k is None
        assert config.thinking_config.thinking_budget is None

    @pytest.mark.parametrize("model", ["gemini-3.7-flash", "gemini-3-pro-preview"])
    def test_interactions_api_drops_unsupported_sampling_parameters(self, model):
        mock_client = Mock()

        with (
            patch("models.llm.llm.genai.Client", return_value=mock_client),
            patch.object(self.llm, "_handle_interactions_response"),
        ):
            self.llm._generate(
                model=model,
                credentials={"google_api_key": "test-key"},
                prompt_messages=[UserPromptMessage(content="Hello")],
                model_parameters={
                    "json_schema": '{"type":"object"}',
                    "grounding": True,
                    "temperature": 0,
                    "top_p": 0.9,
                    "top_k": 40,
                    "thinking_budget": 128,
                },
                stream=False,
            )

        generation_config = mock_client.interactions.create.call_args.kwargs.get(
            "generation_config", {}
        )
        assert not {"temperature", "top_p", "top_k", "thinking_budget"} & (
            generation_config.keys()
        )

    def test_new_model_credentials_validation_omits_sampling_parameters(self):
        mock_client = Mock()

        with patch("models.llm.llm.genai.Client", return_value=mock_client):
            self.llm.validate_credentials(
                model="gemini-3.6-flash",
                credentials={"google_api_key": "test-key"},
            )

        config = mock_client.models.generate_content.call_args.kwargs["config"]
        assert config.max_output_tokens == 20
        assert config.temperature is None
        assert config.top_p is None
        assert config.top_k is None

    @pytest.mark.parametrize(
        "model",
        [
            "gemini-4-argon",
            "gemini-3.8-flash",
            "gemini-3.7-flash",
            "gemini-3.6-flash",
            "gemini-3.5-flash-lite",
        ],
    )
    def test_new_models_reject_assistant_prefill(self, model):
        mock_client = Mock()

        with (
            patch("models.llm.llm.genai.Client", return_value=mock_client),
            pytest.raises(
                InvokeBadRequestError, match="requires a non-empty final user turn"
            ),
        ):
            self.llm._generate(
                model=model,
                credentials={"google_api_key": "test-key"},
                prompt_messages=[
                    AssistantPromptMessage(content="Prefill"),
                    UserPromptMessage(content=""),
                ],
                model_parameters={},
                stream=False,
            )

        mock_client.models.generate_content.assert_not_called()

    def test_gemini_3_7_rejects_assistant_prefill_on_interactions_api(self):
        mock_client = Mock()

        with (
            patch("models.llm.llm.genai.Client", return_value=mock_client),
            pytest.raises(
                InvokeBadRequestError, match="requires a non-empty final user turn"
            ),
        ):
            self.llm._generate(
                model="gemini-3.7-flash",
                credentials={"google_api_key": "test-key"},
                prompt_messages=[AssistantPromptMessage(content="Prefill")],
                model_parameters={
                    "json_schema": '{"type":"object"}',
                    "grounding": True,
                },
                stream=False,
            )

        mock_client.interactions.create.assert_not_called()

    def test_gemini_3_7_validates_converted_interactions_input(self):
        mock_client = Mock()

        with (
            patch("models.llm.llm.genai.Client", return_value=mock_client),
            pytest.raises(
                InvokeBadRequestError, match="requires a non-empty final user turn"
            ),
        ):
            self.llm._generate(
                model="gemini-3.7-flash",
                credentials={"google_api_key": "test-key"},
                prompt_messages=[
                    AssistantPromptMessage(content="Calling a tool"),
                    ToolPromptMessage(
                        content="42",
                        name="lookup",
                        tool_call_id="call-1",
                    ),
                ],
                model_parameters={
                    "json_schema": '{"type":"object"}',
                    "grounding": True,
                },
                stream=False,
            )

        mock_client.interactions.create.assert_not_called()

    def test_multiple_text_system_messages_keep_last_scalar(self):
        messages = [
            SystemPromptMessage(content="First instruction."),
            SystemPromptMessage(content="Second instruction."),
            SystemPromptMessage(
                content=[TextPromptMessageContent(data="Third instruction.")]
            ),
            UserPromptMessage(content="Hello"),
            SystemPromptMessage(
                content=[TextPromptMessageContent(data="Fourth instruction.")]
            ),
        ]

        contents = self.llm._build_gemini_contents(
            prompt_messages=messages,
            genai_client=self.mock_client,
            config=self.mock_config,
        )

        assert [part.text for part in self.mock_config.system_instruction.parts] == [
            "Second instruction.",
            "Third instruction.",
            "Fourth instruction.",
        ]
        assert [part.text for part in contents[0].parts] == ["Hello"]

    def test_empty_scalar_system_clears_previous_instruction_on_fallback(self):
        contents = self.llm._build_gemini_contents(
            prompt_messages=[
                SystemPromptMessage(content="Policy"),
                SystemPromptMessage(content=""),
                SystemPromptMessage(
                    content=[
                        TextPromptMessageContent(data=""),
                        TextPromptMessageContent(data="Task"),
                    ]
                ),
                UserPromptMessage(content="Question"),
            ],
            genai_client=self.mock_client,
            config=self.mock_config,
        )

        assert self.mock_config.system_instruction == ""
        assert [part.text for part in contents[0].parts] == ["Task", "Question"]

    def test_empty_text_system_part_keeps_config_empty(self):
        contents = self.llm._build_gemini_contents(
            prompt_messages=[
                SystemPromptMessage(content=[TextPromptMessageContent(data="")]),
                UserPromptMessage(content="Hello"),
            ],
            genai_client=self.mock_client,
            config=self.mock_config,
        )

        assert self.mock_config.system_instruction is None
        assert [part.text for part in contents[0].parts] == ["Hello"]

    def test_partially_empty_text_system_keeps_user_fallback(self):
        contents = self.llm._build_gemini_contents(
            prompt_messages=[
                SystemPromptMessage(
                    content=[
                        TextPromptMessageContent(data=""),
                        TextPromptMessageContent(data="Instruction"),
                    ]
                ),
                UserPromptMessage(content="Question"),
            ],
            genai_client=self.mock_client,
            config=self.mock_config,
        )

        assert self.mock_config.system_instruction is None
        assert [part.text for part in contents[0].parts] == [
            "Instruction",
            "Question",
        ]

    def test_system_only_text_parts_reach_generation(self):
        mock_client = Mock()

        with patch("models.llm.llm.genai.Client", return_value=mock_client):
            self.llm._generate(
                model="gemini-2.0-flash",
                credentials={"google_api_key": "test-key"},
                prompt_messages=[
                    SystemPromptMessage(
                        content=[
                            TextPromptMessageContent(data="First instruction."),
                            TextPromptMessageContent(data="Second instruction."),
                        ]
                    )
                ],
                model_parameters={},
            )

        contents = mock_client.models.generate_content_stream.call_args.kwargs[
            "contents"
        ]
        assert [part.text for part in contents[0].parts] == [
            "First instruction.",
            "Second instruction.",
        ]
        assert (
            mock_client.models.generate_content_stream.call_args.kwargs[
                "config"
            ].system_instruction
            is None
        )

    @pytest.mark.parametrize(
        "model",
        [
            "gemini-4-argon",
            "gemini-3.8-flash",
            "gemini-3.7-flash",
            "gemini-3.6-flash",
            "gemini-3.5-flash-lite",
        ],
    )
    def test_new_models_accept_scalar_system_only_prompt(self, model):
        mock_client = Mock()

        with (
            patch("models.llm.llm.genai.Client", return_value=mock_client),
            patch.object(self.llm, "_handle_generate_response"),
        ):
            self.llm._generate(
                model=model,
                credentials={"google_api_key": "test-key"},
                prompt_messages=[SystemPromptMessage(content="Instruction")],
                model_parameters={},
                stream=False,
            )

        request = mock_client.models.generate_content.call_args.kwargs
        assert request["config"].system_instruction == "Instruction"
        assert [part.text for part in request["contents"][0].parts] == ["Instruction"]

    @pytest.mark.parametrize(
        "empty_message",
        [
            UserPromptMessage(content=""),
            SystemPromptMessage(content=[]),
        ],
    )
    def test_empty_turn_keeps_legacy_system_only_roles(self, empty_message):
        mock_client = Mock()

        with (
            patch("models.llm.llm.genai.Client", return_value=mock_client),
            patch.object(self.llm, "_handle_generate_response"),
        ):
            self.llm._generate(
                model="gemini-2.0-flash",
                credentials={"google_api_key": "test-key"},
                prompt_messages=[
                    SystemPromptMessage(content="Policy"),
                    SystemPromptMessage(
                        content=[TextPromptMessageContent(data="Task")]
                    ),
                    empty_message,
                ],
                model_parameters={},
                stream=False,
            )

        request = mock_client.models.generate_content.call_args.kwargs
        assert request["config"].system_instruction == "Policy"
        assert [part.text for part in request["contents"][0].parts] == ["Task"]

    @pytest.mark.parametrize(
        "empty_message",
        [
            UserPromptMessage(content=""),
            UserPromptMessage(content=[]),
        ],
    )
    def test_later_empty_turn_disables_text_system_promotion(self, empty_message):
        contents = self.llm._build_gemini_contents(
            prompt_messages=[
                UserPromptMessage(content="Question"),
                AssistantPromptMessage(content="Answer"),
                SystemPromptMessage(
                    content=[TextPromptMessageContent(data="Later policy")]
                ),
                empty_message,
            ],
            genai_client=self.mock_client,
            config=self.mock_config,
        )

        assert self.mock_config.system_instruction is None
        assert [content.role for content in contents] == ["user", "model", "user"]
        assert [part.text for part in contents[-1].parts] == ["Later policy"]

    def test_structured_output_keeps_legacy_system_fallback(self):
        mock_client = Mock()

        with (
            patch("models.llm.llm.genai.Client", return_value=mock_client),
            patch.object(self.llm, "_handle_generate_response"),
        ):
            self.llm._code_block_mode_wrapper(
                model="gemini-pro",
                credentials={"google_api_key": "test-key"},
                prompt_messages=[
                    SystemPromptMessage(content=[TextPromptMessageContent(data="")]),
                    SystemPromptMessage(
                        content=[TextPromptMessageContent(data="Task")]
                    ),
                    UserPromptMessage(content="Question"),
                ],
                model_parameters={"response_format": "JSON"},
                stream=False,
            )

        request = mock_client.models.generate_content.call_args.kwargs
        assert isinstance(request["config"].system_instruction, str)
        assert [part.text for part in request["contents"][0].parts] == [
            "Task",
            "Question\n```JSON\n",
        ]

    def test_text_system_fallback_keeps_user_before_assistant(self):
        contents = self.llm._build_gemini_contents(
            prompt_messages=[
                SystemPromptMessage(
                    content=[TextPromptMessageContent(data="Instruction")]
                ),
                AssistantPromptMessage(content="Answer"),
            ],
            genai_client=self.mock_client,
            config=self.mock_config,
        )

        assert self.mock_config.system_instruction is None
        assert [content.role for content in contents] == ["user", "model"]
        assert [part.text for part in contents[0].parts] == ["Instruction"]

    def test_text_system_fallback_keeps_tool_response_with_user_content(self):
        contents = self.llm._build_gemini_contents(
            prompt_messages=[
                SystemPromptMessage(
                    content=[TextPromptMessageContent(data="Instruction")]
                ),
                ToolPromptMessage(
                    name="lookup",
                    content="Result",
                    tool_call_id="call-1",
                ),
            ],
            genai_client=self.mock_client,
            config=self.mock_config,
        )

        assert self.mock_config.system_instruction is None
        assert [part.text for part in contents[0].parts[:1]] == ["Instruction"]
        assert contents[0].parts[1].function_response.name == "lookup"

    def test_empty_user_keeps_scalar_system_request_shape(self):
        contents = self.llm._build_gemini_contents(
            prompt_messages=[
                SystemPromptMessage(content="Policy"),
                UserPromptMessage(content=""),
            ],
            genai_client=self.mock_client,
            config=self.mock_config,
        )

        assert self.mock_config.system_instruction == "Policy"
        assert len(contents) == 1
        assert contents[0].role == "user"
        assert contents[0].parts == []

    def test_system_message_with_multimodal_content(self):
        """Test that system messages with list content are converted to user messages"""
        messages = [
            SystemPromptMessage(
                content=[
                    TextPromptMessageContent(data="System context with image:"),
                    ImagePromptMessageContent(
                        format="png",
                        base64_data="iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==",
                        mime_type="image/png",
                    ),
                ]
            ),
            SystemPromptMessage(content=[TextPromptMessageContent(data="After image")]),
            UserPromptMessage(content="Question"),
        ]

        # Mock the file upload since we have multimodal content
        from unittest.mock import Mock, patch

        mock_client = Mock()
        mock_file = Mock()
        mock_file.uri = "gs://test-file-uri"
        mock_file.mime_type = "image/png"
        mock_file.state.name = "ACTIVE"
        mock_client.files.upload.return_value = mock_file
        mock_client.files.get.return_value = mock_file

        with patch("tempfile.NamedTemporaryFile"), patch("os.unlink"):
            contents = self.llm._build_gemini_contents(
                prompt_messages=messages,
                genai_client=mock_client,
                config=self.mock_config,
            )

        assert len(contents) == 1
        assert contents[0].role == "user"
        assert self.mock_config.system_instruction is None
        assert len(contents[0].parts) == 4
        assert contents[0].parts[0].text == "System context with image:"
        assert contents[0].parts[1].file_data.file_uri == "gs://test-file-uri"
        assert contents[0].parts[2].text == "After image"
        assert contents[0].parts[3].text == "Question"

    def test_tool_message(self):
        """Test conversion of tool prompt messages"""
        messages = [
            ToolPromptMessage(
                name="get_weather",
                content="The weather is sunny and 72°F",
                tool_call_id=f"get_weather_{int(time.time())}",
            )
        ]

        contents = self.llm._build_gemini_contents(
            prompt_messages=messages,
            genai_client=self.mock_client,
            config=self.mock_config,
        )

        assert len(contents) == 1
        assert contents[0].role == "user"
        assert len(contents[0].parts) == 1
        assert contents[0].parts[0].function_response.name == "get_weather"
        assert contents[0].parts[0].function_response.response == {
            "response": "The weather is sunny and 72°F"
        }
        assert contents[0].parts[0].function_response.id == messages[0].tool_call_id

    def test_parallel_tool_call_ids_round_trip(self):
        """Test conversion of parallel tool calls and responses"""
        messages = [
            AssistantPromptMessage(
                content="I'll check the weather for you",
                tool_calls=[
                    AssistantPromptMessage.ToolCall(
                        id="call_123",
                        type="function",
                        function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                            name="get_weather", arguments='{"location": "New York"}'
                        ),
                    ),
                    AssistantPromptMessage.ToolCall(
                        id="call_456",
                        type="function",
                        function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                            name="get_time",
                            arguments='{"timezone": "America/New_York"}',
                        ),
                    ),
                ],
            ),
            ToolPromptMessage(
                name="get_weather", content="Sunny", tool_call_id="call_123"
            ),
            ToolPromptMessage(
                name="get_time", content="12:00", tool_call_id="call_456"
            ),
        ]

        contents = self.llm._build_gemini_contents(
            prompt_messages=messages,
            genai_client=self.mock_client,
            config=self.mock_config,
        )

        assert len(contents) == 2
        assert contents[0].role == "model"
        assert len(contents[0].parts) == 3
        assert contents[0].parts[0].text == "I'll check the weather for you"
        assert contents[0].parts[1].function_call.name == "get_weather"
        assert contents[0].parts[1].function_call.args == {"location": "New York"}
        assert contents[0].parts[1].function_call.id == "call_123"
        assert contents[0].parts[2].function_call.name == "get_time"
        assert contents[0].parts[2].function_call.id == "call_456"
        assert contents[1].role == "user"
        assert [part.function_response.id for part in contents[1].parts] == [
            "call_123",
            "call_456",
        ]

    def test_role_alternation_merging(self):
        """Test that consecutive messages with the same role are merged"""
        messages = [
            UserPromptMessage(content="First user message"),
            UserPromptMessage(content="Second user message"),
            AssistantPromptMessage(content="Assistant response"),
            UserPromptMessage(content="Third user message"),
            UserPromptMessage(content="Fourth user message"),
        ]

        contents = self.llm._build_gemini_contents(
            prompt_messages=messages,
            genai_client=self.mock_client,
            config=self.mock_config,
        )

        # Should have 3 contents after merging consecutive user messages
        assert len(contents) == 3

        # First content: merged user messages
        assert contents[0].role == "user"
        assert len(contents[0].parts) == 2
        assert contents[0].parts[0].text == "First user message"
        assert contents[0].parts[1].text == "Second user message"

        # Second content: assistant message
        assert contents[1].role == "model"
        assert len(contents[1].parts) == 1
        assert contents[1].parts[0].text == "Assistant response"

        # Third content: merged user messages
        assert contents[2].role == "user"
        assert len(contents[2].parts) == 2
        assert contents[2].parts[0].text == "Third user message"
        assert contents[2].parts[1].text == "Fourth user message"

    def test_mixed_message_types_with_role_merging(self):
        """Test complex conversation with mixed message types and role merging"""
        tool_id = "gemini_call_current_time_1754935692572538600"
        messages = [
            SystemPromptMessage(content="You are a helpful assistant"),
            UserPromptMessage(content="Hello"),
            AssistantPromptMessage(content="Hello! How can I help you?"),
            UserPromptMessage(
                content=[TextPromptMessageContent(data="Get current time")]
            ),
            AssistantPromptMessage(
                content="Yes, I can help you",
                tool_calls=[
                    AssistantPromptMessage.ToolCall(
                        id=tool_id,
                        type="function",
                        function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                            name="current_time", arguments="{}"
                        ),
                    )
                ],
            ),
            ToolPromptMessage(
                name="current_time", content="2025-08-12 02:08:12", tool_call_id=tool_id
            ),
        ]

        contents = self.llm._build_gemini_contents(
            prompt_messages=messages,
            genai_client=self.mock_client,
            config=self.mock_config,
        )

        # System message sets instruction, not in contents
        assert self.mock_config.system_instruction == "You are a helpful assistant"

        # Should have 5 contents after processing
        assert len(contents) == 5

        # First: merged user messages
        assert contents[0].role == "user"
        assert len(contents[0].parts) == 1
        assert contents[0].parts[0].text == "Hello"

        # Second: assistant message
        assert contents[1].role == "model"
        assert contents[1].parts[0].text == "Hello! How can I help you?"

        # Third: tool message (becomes user role)
        assert contents[2].role == "user"
        assert contents[2].parts[0].text == "Get current time"
        assert len(contents[2].parts) == 1

        # Fourth: final user message
        assert contents[3].role == "model"
        assert contents[3].parts[0].text == "Yes, I can help you"
        assert not contents[3].parts[0].function_call
        assert contents[3].parts[1].function_call.name == "current_time"
        assert contents[3].parts[1].function_call.args == {}
        assert contents[3].parts[1].function_call.id == tool_id

        assert contents[4].role == "user"
        assert contents[4].parts[0].function_response.name == "current_time"
        assert contents[4].parts[0].function_response.id == tool_id
        _r = contents[4].parts[0].function_response.response.get("response")
        assert _r == "2025-08-12 02:08:12"

    def test_empty_message_list(self):
        """Test handling of empty message list"""
        contents = self.llm._build_gemini_contents(
            prompt_messages=[], genai_client=self.mock_client, config=self.mock_config
        )

        assert contents == []

    def test_message_with_empty_content(self):
        """Test handling of messages with empty content

        Assistant messages with empty parts are filtered out to avoid invalid requests.
        This ensures clean message history for Gemini API calls.
        """
        # Test case 1: Assistant message with empty string content is filtered out
        messages = [
            AssistantPromptMessage(content=""),
            UserPromptMessage(content="Hello"),
        ]

        contents = self.llm._build_gemini_contents(
            prompt_messages=messages,
            genai_client=self.mock_client,
            config=self.mock_config,
        )

        # Empty assistant message is filtered out, only user message remains
        assert len(contents) == 1
        assert contents[0].role == "user"
        assert contents[0].parts[0].text == "Hello"

        # Test case 2: Assistant message with only thinking tags is filtered out
        messages = [
            AssistantPromptMessage(content="<think>Internal thoughts only</think>"),
            UserPromptMessage(content="Hi"),
        ]

        contents = self.llm._build_gemini_contents(
            prompt_messages=messages,
            genai_client=self.mock_client,
            config=self.mock_config,
        )

        # After removing thinking tags, content is empty and filtered out
        assert len(contents) == 1
        assert contents[0].role == "user"
        assert contents[0].parts[0].text == "Hi"

        # Test case 3: Empty assistant message is filtered, non-empty one is kept
        messages = [
            UserPromptMessage(content="Question"),
            AssistantPromptMessage(content=""),
            AssistantPromptMessage(content="Actual response"),
            UserPromptMessage(content="Thanks"),
        ]

        contents = self.llm._build_gemini_contents(
            prompt_messages=messages,
            genai_client=self.mock_client,
            config=self.mock_config,
        )

        # Empty assistant message filtered out, remaining messages properly ordered
        assert len(contents) == 3
        assert contents[0].role == "user"
        assert contents[0].parts[0].text == "Question"
        assert contents[1].role == "model"
        assert len(contents[1].parts) == 1
        assert contents[1].parts[0].text == "Actual response"
        assert contents[2].role == "user"
        assert contents[2].parts[0].text == "Thanks"

    def test_consecutive_user_messages(self):
        """Test that consecutive UserPromptMessage inputs are properly merged"""
        messages = [
            UserPromptMessage(content="First question"),
            UserPromptMessage(content="Second question"),
        ]

        contents = self.llm._build_gemini_contents(
            prompt_messages=messages,
            genai_client=self.mock_client,
            config=self.mock_config,
        )

        # Two consecutive user messages should be merged into one content
        assert len(contents) == 1
        assert contents[0].role == "user"
        assert len(contents[0].parts) == 2
        assert contents[0].parts[0].text == "First question"
        assert contents[0].parts[1].text == "Second question"

        # Test with more consecutive user messages
        messages = [
            UserPromptMessage(content="Question 1"),
            UserPromptMessage(content="Question 2"),
            UserPromptMessage(content="Question 3"),
            UserPromptMessage(content="Question 4"),
        ]

        contents = self.llm._build_gemini_contents(
            prompt_messages=messages,
            genai_client=self.mock_client,
            config=self.mock_config,
        )

        # All four user messages should be merged into one content
        assert len(contents) == 1
        assert contents[0].role == "user"
        assert len(contents[0].parts) == 4
        assert contents[0].parts[0].text == "Question 1"
        assert contents[0].parts[1].text == "Question 2"
        assert contents[0].parts[2].text == "Question 3"
        assert contents[0].parts[3].text == "Question 4"

        # Test with mixed content types in consecutive user messages
        messages = [
            UserPromptMessage(content="Text message"),
            UserPromptMessage(
                content=[
                    TextPromptMessageContent(data="Another text"),
                    TextPromptMessageContent(data="And more text"),
                ]
            ),
            UserPromptMessage(content="Final message"),
        ]

        contents = self.llm._build_gemini_contents(
            prompt_messages=messages,
            genai_client=self.mock_client,
            config=self.mock_config,
        )

        # All user messages should be merged into one content with all parts
        assert len(contents) == 1
        assert contents[0].role == "user"
        assert len(contents[0].parts) == 4
        assert contents[0].parts[0].text == "Text message"
        assert contents[0].parts[1].text == "Another text"
        assert contents[0].parts[2].text == "And more text"
        assert contents[0].parts[3].text == "Final message"

    def test_multimodal_user_message(self):
        """Test user message with mixed text and image content"""
        from unittest.mock import Mock, patch

        messages = [
            UserPromptMessage(
                content=[
                    TextPromptMessageContent(data="What's in this image?"),
                    ImagePromptMessageContent(
                        format="jpeg",
                        base64_data="dGVzdCBpbWFnZSBkYXRh",  # "test image data" in base64
                        mime_type="image/jpeg",
                    ),
                ]
            )
        ]

        # Mock the file upload
        mock_client = Mock()
        mock_file = Mock()
        mock_file.uri = "gs://test-bucket/test-image.jpg"
        mock_file.mime_type = "image/jpeg"
        mock_file.state.name = "ACTIVE"
        mock_client.files.upload.return_value = mock_file
        mock_client.files.get.return_value = mock_file

        with patch("tempfile.NamedTemporaryFile"), patch("os.unlink"):
            contents = self.llm._build_gemini_contents(
                prompt_messages=messages,
                genai_client=mock_client,
                config=self.mock_config,
            )

        assert len(contents) == 1
        assert contents[0].role == "user"
        assert len(contents[0].parts) == 2
        assert contents[0].parts[0].text == "What's in this image?"
        assert (
            contents[0].parts[1].file_data.file_uri == "gs://test-bucket/test-image.jpg"
        )
        assert contents[0].parts[1].file_data.mime_type == "image/jpeg"

    def test_file_url_prefix_handling(self):
        """Test handling of file_server_url_prefix parameter"""
        from unittest.mock import Mock, patch

        messages = [
            UserPromptMessage(
                content=[
                    TextPromptMessageContent(data="Check this document"),
                    DocumentPromptMessageContent(
                        format="pdf",
                        url="/files/document.pdf",
                        mime_type="application/pdf",
                    ),
                ]
            )
        ]

        # Mock the file upload and HTTP request
        mock_client = Mock()
        mock_file = Mock()
        mock_file.uri = "gs://test-bucket/document.pdf"
        mock_file.mime_type = "application/pdf"
        mock_file.state.name = "ACTIVE"
        mock_client.files.upload.return_value = mock_file
        mock_client.files.get.return_value = mock_file

        with (
            patch("tempfile.NamedTemporaryFile"),
            patch("os.unlink"),
            patch("requests.get") as mock_get,
            patch.object(GeminiFilePartFactory, "_validate_download_host"),
        ):
            mock_response = Mock()
            mock_response.content = b"PDF content"
            mock_response.status_code = 200
            mock_response.raise_for_status = Mock()
            mock_get.return_value = mock_response

            contents = self.llm._build_gemini_contents(
                prompt_messages=messages,
                genai_client=mock_client,
                config=self.mock_config,
                file_server_url_prefix="https://example.com/api",
            )

        # Verify the URL was constructed correctly
        mock_get.assert_called_once()
        called_url = mock_get.call_args[0][0]
        assert called_url == "https://example.com/api/files/document.pdf"

        assert len(contents) == 1
        assert contents[0].role == "user"
        assert len(contents[0].parts) == 2
        assert contents[0].parts[0].text == "Check this document"
        assert (
            contents[0].parts[1].file_data.file_uri == "gs://test-bucket/document.pdf"
        )


class TestHandleGenerateResponse:
    """Test suite for the _handle_generate_response method

    This class tests that non-streaming responses return structured content
    (list of PromptMessageContent) instead of plain strings, fixing the
    "'str' object has no attribute 'get'" error (issue #29977).
    """

    def setup_method(self):
        """Setup test fixtures"""
        self.llm = GoogleLargeLanguageModel([])
        self.credentials = {"google_api_key": "test_key"}

    @staticmethod
    def _usage() -> LLMUsage:
        return LLMUsage(
            prompt_tokens=2,
            prompt_unit_price=Decimal("1.5"),
            prompt_price_unit=Decimal("0.000001"),
            prompt_price=Decimal("3"),
            completion_tokens=2,
            completion_unit_price=Decimal("7.5"),
            completion_price_unit=Decimal("0.000001"),
            completion_price=Decimal("15"),
            total_tokens=4,
            total_price=Decimal("18"),
            currency="USD",
            latency=0,
        )

    @pytest.mark.parametrize(
        ("actual_tier", "requested_tier", "multiplier"),
        [
            ("flex", types.ServiceTier.PRIORITY, Decimal("0.5")),
            ("standard", types.ServiceTier.FLEX, Decimal("1")),
            ("priority", None, Decimal("1.8")),
            (None, types.ServiceTier.FLEX, Decimal("0.5")),
        ],
    )
    def test_service_tier_pricing(
        self,
        actual_tier: str | None,
        requested_tier: types.ServiceTier | None,
        multiplier: Decimal,
    ):
        headers = (
            {"X-Gemini-Service-Tier": actual_tier} if actual_tier is not None else {}
        )
        response = types.GenerateContentResponse(
            sdk_http_response=types.HttpResponse(headers=headers)
        )
        usage = self._usage()

        result = self.llm._apply_service_tier_pricing(usage, response, requested_tier)

        assert result.prompt_unit_price == Decimal("1.5") * multiplier
        assert result.prompt_price == Decimal("3") * multiplier
        assert result.completion_unit_price == Decimal("7.5") * multiplier
        assert result.completion_price == Decimal("15") * multiplier
        assert result.total_price == Decimal("18") * multiplier

    @pytest.mark.parametrize("stream", [False, True])
    def test_generation_applies_requested_service_tier_pricing(
        self, stream: bool
    ) -> None:
        response = types.GenerateContentResponse(
            candidates=[
                types.Candidate(
                    content=types.Content(
                        role="model", parts=[types.Part.from_text(text="OK")]
                    ),
                    finish_reason=types.FinishReason.STOP,
                )
            ],
            usage_metadata=types.GenerateContentResponseUsageMetadata(
                prompt_tokens_details=[
                    types.ModalityTokenCount(
                        modality=types.MediaModality.TEXT, token_count=2
                    )
                ],
                candidates_token_count=2,
            ),
            sdk_http_response=types.HttpResponse(headers={}),
        )
        client = Mock()
        client.models.generate_content.return_value = response
        client.models.generate_content_stream.return_value = iter([response])

        with (
            patch("models.llm.llm.genai.Client", return_value=client),
            patch.object(self.llm, "_calc_response_usage", return_value=self._usage()),
        ):
            result = self.llm._generate(
                model="gemini-3.6-flash",
                credentials=self.credentials,
                prompt_messages=[UserPromptMessage(content="Reply with OK.")],
                model_parameters={"service_tier": "flex"},
                stream=stream,
            )
            usage = list(result)[-1].delta.usage if stream else result.usage

        assert usage is not None
        assert usage.prompt_price == Decimal("1.5")
        assert usage.completion_price == Decimal("7.5")
        assert usage.total_price == Decimal("9")

    def test_non_streaming_response_returns_structured_content(self):
        """Test that non-streaming response returns content as list of PromptMessageContent

        This is the core test for issue #29977. Previously, non-image models would return
        AssistantPromptMessage(content=response.text) where content is a string.
        Now all models use _parse_parts which returns content as a list.
        """
        # Create mock response with text content
        mock_part = Mock()
        mock_part.text = "Hello, I am Gemini!"
        mock_part.thought = None
        mock_part.executable_code = None
        mock_part.code_execution_result = None
        mock_part.function_call = None
        mock_part.inline_data = None

        mock_content = Mock()
        mock_content.parts = [mock_part]

        mock_candidate = Mock()
        mock_candidate.content = mock_content

        mock_usage = types.GenerateContentResponseUsageMetadata(
            prompt_token_count=2, candidates_token_count=10
        )

        mock_response = Mock()
        mock_response.candidates = [mock_candidate]
        mock_response.usage_metadata = mock_usage

        prompt_messages = [UserPromptMessage(content="Hello")]

        result = self.llm._handle_generate_response(
            model="gemini-2.0-flash",
            credentials=self.credentials,
            response=mock_response,
            prompt_messages=prompt_messages,
        )

        # The key assertion: content should be a list, not a string
        assert isinstance(result.message.content, list), (
            "Response content should be a list of PromptMessageContent, not a string"
        )
        assert len(result.message.content) == 1
        assert isinstance(result.message.content[0], TextPromptMessageContent)
        assert result.message.content[0].data == "Hello, I am Gemini!"

    def test_non_streaming_response_with_function_call(self):
        """Test non-streaming response with function call returns structured content"""
        mock_function_call = Mock()
        mock_function_call.id = "call_123"
        mock_function_call.name = "get_weather"
        mock_function_call.args = {"location": "Tokyo"}

        mock_part = Mock()
        mock_part.text = None
        mock_part.thought = None
        mock_part.executable_code = None
        mock_part.code_execution_result = None
        mock_part.function_call = mock_function_call
        mock_part.inline_data = None

        mock_content = Mock()
        mock_content.parts = [mock_part]

        mock_candidate = Mock()
        mock_candidate.content = mock_content

        mock_usage = types.GenerateContentResponseUsageMetadata(
            prompt_token_count=2, candidates_token_count=5
        )

        mock_response = Mock()
        mock_response.candidates = [mock_candidate]
        mock_response.usage_metadata = mock_usage

        prompt_messages = [UserPromptMessage(content="What's the weather?")]

        result = self.llm._handle_generate_response(
            model="gemini-2.0-flash",
            credentials=self.credentials,
            response=mock_response,
            prompt_messages=prompt_messages,
        )

        # Content should be a list (possibly empty if only function call)
        assert isinstance(result.message.content, list)
        # Should have tool calls
        assert len(result.message.tool_calls) == 1
        assert result.message.tool_calls[0].id == "call_123"
        assert result.message.tool_calls[0].function.name == "get_weather"

    def test_non_streaming_response_with_mixed_content(self):
        """Test non-streaming response with text and function call"""
        mock_function_call = Mock()
        mock_function_call.id = "call_456"
        mock_function_call.name = "search"
        mock_function_call.args = {"query": "test"}

        mock_text_part = Mock()
        mock_text_part.text = "Let me search for that."
        mock_text_part.thought = None
        mock_text_part.executable_code = None
        mock_text_part.code_execution_result = None
        mock_text_part.function_call = None
        mock_text_part.inline_data = None

        mock_func_part = Mock()
        mock_func_part.text = None
        mock_func_part.thought = None
        mock_func_part.executable_code = None
        mock_func_part.code_execution_result = None
        mock_func_part.function_call = mock_function_call
        mock_func_part.inline_data = None

        mock_content = Mock()
        mock_content.parts = [mock_text_part, mock_func_part]

        mock_candidate = Mock()
        mock_candidate.content = mock_content

        mock_usage = types.GenerateContentResponseUsageMetadata(
            prompt_token_count=2, candidates_token_count=15
        )

        mock_response = Mock()
        mock_response.candidates = [mock_candidate]
        mock_response.usage_metadata = mock_usage

        prompt_messages = [UserPromptMessage(content="Search for something")]

        result = self.llm._handle_generate_response(
            model="gemini-2.0-flash",
            credentials=self.credentials,
            response=mock_response,
            prompt_messages=prompt_messages,
        )

        # Content should be a list with text content
        assert isinstance(result.message.content, list)
        assert len(result.message.content) == 1
        assert result.message.content[0].data == "Let me search for that."
        # Should also have tool calls
        assert len(result.message.tool_calls) == 1
        assert result.message.tool_calls[0].function.name == "search"

    @pytest.mark.parametrize("stream", [False, True])
    @pytest.mark.parametrize(
        ("visible_text", "thought_flag"),
        [
            ("I will check the weather.", None),
            ("I will check the weather.", False),
            (None, None),
        ],
    )
    def test_thinking_tool_history_round_trip(self, stream, visible_text, thought_flag):
        model = "gemini-2.5-pro"
        prompt = UserPromptMessage(content="What is the weather in Paris?")
        call = types.FunctionCall(id="call_1", name="weather", args={"city": "Paris"})
        parts = [
            types.Part(thought=True, text="Planning the "),
            types.Part(thought=True, text="weather lookup."),
        ]
        if visible_text:
            parts.append(types.Part(text=visible_text, thought=thought_flag))
        parts.append(types.Part(function_call=call))

        def response(parts, *, finished=False):
            return types.GenerateContentResponse(
                candidates=[
                    types.Candidate(
                        content=types.Content(role="model", parts=parts),
                        finish_reason=types.FinishReason.STOP if finished else None,
                    )
                ],
                usage_metadata=types.GenerateContentResponseUsageMetadata(
                    prompt_token_count=10, candidates_token_count=20
                )
                if finished
                else None,
            )

        client = Mock()
        client.models.generate_content.return_value = response(parts, finished=True)
        client.models.generate_content_stream.return_value = iter(
            [response([part]) for part in parts] + [response([], finished=True)]
        )
        with (
            patch("models.llm.llm.genai.Client", return_value=client),
            self.llm.timing_context(),
        ):
            result = self.llm._generate(
                model=model,
                credentials=self.credentials,
                prompt_messages=[prompt],
                model_parameters={"include_thoughts": True},
                tools=[
                    PromptMessageTool(
                        name=call.name, description="Check the weather", parameters={}
                    )
                ],
                stream=stream,
            )
            if stream:
                assistant = AssistantPromptMessage(content=[])
                for chunk in result:
                    assistant.content.extend(chunk.delta.message.content)
                    assistant.tool_calls.extend(chunk.delta.message.tool_calls)
            else:
                assistant = result.message

        assert assistant.content[0].data == "<think>\n\n"
        assert len(assistant.tool_calls) == 1
        expected_parts = []
        if visible_text:
            expected_parts.append(
                types.Part(
                    text=visible_text, thought_signature=DEFAULT_THOUGHT_SIGNATURE
                )
            )
        expected_parts.append(
            types.Part(function_call=call, thought_signature=DEFAULT_THOUGHT_SIGNATURE)
        )
        tool_result = ToolPromptMessage(
            name=call.name, tool_call_id=call.id, content="Sunny"
        )
        joined = assistant.model_copy(
            update={"content": "".join(block.data for block in assistant.content)}
        )
        for replay in (assistant, joined):
            contents = self.llm._build_gemini_contents(
                [prompt, replay, tool_result], client, types.GenerateContentConfig()
            )
            assert contents[1] == types.Content(role="model", parts=expected_parts)
            assert contents[2] == types.Content(
                role="user",
                parts=[
                    types.Part(
                        function_response=types.FunctionResponse(
                            id=call.id, name=call.name, response={"response": "Sunny"}
                        )
                    )
                ],
            )
