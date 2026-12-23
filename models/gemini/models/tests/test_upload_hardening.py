"""Tests for Gemini upload hardening (A2/A3/N1) and JSON Schema tools (B1).

These cover the behaviours added by the file-upload and tool-schema fix:

- Office/OpenDocument payloads are accepted (no more blacklist filtering).
- Generic MIME types resolve via the extension table; unknown formats fail
  explicitly instead of being silently dropped.
- Files API polling handles ACTIVE / FAILED / unknown states, a deadline and
  cleanup of non-ACTIVE files.
- Inline mode rejects payloads above the per-modality limit with a clear error
  and never switches silently to the Files API.
- File cache keys are isolated per API key (multi-tenant safety).
- Function declarations use the native ``parameters_json_schema`` field.
"""

import base64
import time
from unittest.mock import Mock, patch

import pytest
from dify_plugin.entities.model.message import (
    DocumentPromptMessageContent,
    ImagePromptMessageContent,
    PromptMessageTool,
)
from dify_plugin.errors.model import InvokeBadRequestError, InvokeError
from google.genai import types

from models.llm.file_parts import (
    GeminiFileMode,
    GeminiFilePartFactory,
)
from models.llm.llm import (
    GoogleLargeLanguageModel,
    _interactions_media_block,
)


class MemoryFileCache:
    def __init__(self):
        self._values = {}

    def exists(self, key):
        return key in self._values

    def get(self, key):
        return self._values.get(key)

    def setex(self, key, expires_in_seconds, value):
        self._values[key] = value


def _factory(mode=GeminiFileMode.FILES_API, api_key="key-1", mock_client=None):
    client = mock_client or Mock()
    return GeminiFilePartFactory(
        genai_client=client,
        file_server_url_prefix=None,
        cache=MemoryFileCache(),
        mode=mode,
        api_key=api_key,
    )


def _active_file(mime="application/pdf", uri="gs://bucket/obj"):
    f = Mock()
    f.uri = uri
    f.mime_type = mime
    f.state.name = "ACTIVE"
    return f


class TestOfficeDocumentsAccepted:
    def test_docx_upload_is_accepted(self):
        docx = DocumentPromptMessageContent(
            format="docx",
            base64_data=base64.b64encode(b"PK\x03\x04" + b"\x00" * 8).decode(),
            mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        factory = _factory()
        factory.genai_client.files.upload.return_value = _active_file(
            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        )
        with patch("tempfile.NamedTemporaryFile"), patch("os.unlink"):
            part = factory.build_part(docx)
        assert part.file_data.mime_type == (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        )

    def test_generic_mime_resolves_via_extension(self):
        docx = DocumentPromptMessageContent(
            format="docx",
            base64_data=base64.b64encode(b"data").decode(),
            mime_type="application/octet-stream",
        )
        factory = _factory()
        factory.genai_client.files.upload.return_value = _active_file(
            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        )
        with patch("tempfile.NamedTemporaryFile"), patch("os.unlink"):
            part = factory.build_part(docx)
        assert part.file_data.mime_type == (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        )

    def test_unknown_format_raises_explicitly(self):
        mystery = DocumentPromptMessageContent(
            format="mystery",
            base64_data=base64.b64encode(b"data").decode(),
            mime_type="application/octet-stream",
        )
        factory = _factory()
        with pytest.raises(InvokeBadRequestError, match="Unsupported or unrecognized"):
            factory.build_part(mystery)


class TestUploadPolling:
    def test_active_file_immediate(self):
        factory = _factory()
        factory.genai_client.files.upload.return_value = _active_file()
        with (
            patch("tempfile.NamedTemporaryFile"),
            patch("os.unlink"),
            patch("time.sleep") as mock_sleep,
        ):
            uploaded = factory.upload_payload(
                Mock(data=b"data", mime_type="application/pdf")
            )
        assert uploaded.uri == "gs://bucket/obj"
        mock_sleep.assert_not_called()

    def test_active_file_state_as_string_is_recognised(self):
        """`file.state` may arrive as a plain string (deserialized/mocked)."""
        file_obj = Mock()
        file_obj.uri = "gs://bucket/obj"
        file_obj.mime_type = "application/pdf"
        file_obj.state = "ACTIVE"  # string, not a FileState enum
        factory = _factory()
        factory.genai_client.files.upload.return_value = file_obj
        with (
            patch("tempfile.NamedTemporaryFile"),
            patch("os.unlink"),
        ):
            uploaded = factory.upload_payload(
                Mock(data=b"data", mime_type="application/pdf")
            )
        assert uploaded.uri == "gs://bucket/obj"
        # ACTIVE file must NOT be deleted in cleanup
        factory.genai_client.files.delete.assert_not_called()

    def test_failed_state_raises(self):
        failed = Mock()
        failed.state.name = "FAILED"
        failed.error.message = "Password protected PDF"
        factory = _factory()
        factory.genai_client.files.upload.return_value = failed
        with (
            patch("tempfile.NamedTemporaryFile"),
            patch("os.unlink"),
        ):
            with pytest.raises(InvokeBadRequestError, match="Password protected PDF"):
                factory.upload_payload(
                    Mock(data=b"data", mime_type="application/pdf")
                )

    def test_empty_payload_raises(self):
        empty_doc = DocumentPromptMessageContent(
            format="pdf",
            url="https://example.com/empty.pdf",
            mime_type="application/pdf",
        )
        factory = _factory()
        with (
            patch("requests.get") as mock_get,
            patch("os.unlink"),
            patch.object(
                GeminiFilePartFactory, "_validate_download_host"
            ),
        ):
            mock_response = Mock()
            mock_response.content = b""
            mock_response.status_code = 200
            mock_response.raise_for_status = Mock()
            mock_get.return_value = mock_response
            with pytest.raises(InvokeBadRequestError, match="empty"):
                factory.read_payload(empty_doc)

    def test_timeout_raises_and_cleans_up(self):
        processing = Mock()
        processing.state.name = "PROCESSING"
        processing.name = "files/123"
        processing.uri = None
        processing.mime_type = "application/pdf"
        factory = _factory()
        factory.genai_client.files.upload.return_value = processing

        real_monotonic = time.monotonic
        clock = {"now": real_monotonic()}

        def fake_monotonic():
            # Advance the clock so the deadline is crossed on the next check.
            clock["now"] += 10_000
            return clock["now"]

        with (
            patch("tempfile.NamedTemporaryFile"),
            patch("os.unlink"),
            patch("time.sleep"),
            patch("models.llm.file_parts.time.monotonic", side_effect=fake_monotonic),
        ):
            with pytest.raises(InvokeError, match="Timed out"):
                factory.upload_payload(
                    Mock(data=b"data", mime_type="application/pdf")
                )

        # Best-effort cleanup should have been attempted
        factory.genai_client.files.delete.assert_called_once()
        assert factory.genai_client.files.delete.call_args.kwargs["name"] == "files/123"

    def test_processing_to_active_polls_then_uses_file(self):
        processing = Mock()
        processing.state.name = "PROCESSING"
        processing.name = "files/123"
        factory = _factory()
        active = _active_file()
        active.state.name = "ACTIVE"
        active.name = "files/123"
        factory.genai_client.files.upload.return_value = processing
        factory.genai_client.files.get.return_value = active

        with (
            patch("tempfile.NamedTemporaryFile"),
            patch("os.unlink"),
            patch("time.sleep"),
        ):
            uploaded = factory.upload_payload(
                Mock(data=b"data", mime_type="application/pdf")
            )
        assert uploaded.uri == "gs://bucket/obj"
        factory.genai_client.files.get.assert_called_once()
        # per-call timeout must be bounded, not 900_000ms
        get_config = factory.genai_client.files.get.call_args.kwargs["config"]
        assert get_config.http_options.timeout <= 30_000


class TestInlineLimits:
    def test_inline_document_overflow_raises(self):
        docx = DocumentPromptMessageContent(
            format="docx",
            base64_data=base64.b64encode(b"x" * 4096).decode(),
            mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        factory = _factory(mode=GeminiFileMode.INLINE)
        with patch(
            "models.llm.file_parts.INLINE_DOCUMENT_MAX_BYTES", 1024
        ):
            with pytest.raises(
                InvokeBadRequestError, match="exceeds the Gemini inline limit"
            ):
                factory.build_part(docx)

    def test_inline_image_overflow_raises(self):
        image = ImagePromptMessageContent(
            format="jpeg",
            base64_data=base64.b64encode(b"x" * 4096).decode(),
            mime_type="image/jpeg",
        )
        factory = _factory(mode=GeminiFileMode.INLINE)
        with patch("models.llm.file_parts.INLINE_IMAGE_MAX_BYTES", 1024):
            with pytest.raises(
                InvokeBadRequestError, match="exceeds the Gemini inline limit"
            ):
                factory.build_part(image)

    def test_inline_under_limit_uses_inline(self):
        image = ImagePromptMessageContent(
            format="jpeg",
            base64_data=base64.b64encode(b"small").decode(),
            mime_type="image/jpeg",
        )
        factory = _factory(mode=GeminiFileMode.INLINE)
        part = factory.build_part(image)
        assert part.inline_data is not None
        factory.genai_client.files.upload.assert_not_called()

    def test_inline_two_images_hit_20mb_aggregate(self):
        """The documented inline limit for images/audio is 20 MB *total*, so
        two comfortably-under-limit images that together exceed it must be
        rejected (not sent to the API)."""
        image_a = ImagePromptMessageContent(
            format="jpeg",
            base64_data=base64.b64encode(b"x" * 12 * 1024 * 1024).decode(),
            mime_type="image/jpeg",
        )
        image_b = ImagePromptMessageContent(
            format="jpeg",
            base64_data=base64.b64encode(b"y" * 12 * 1024 * 1024).decode(),
            mime_type="image/jpeg",
        )
        factory = _factory(mode=GeminiFileMode.INLINE)
        with (
            patch(
                "models.llm.file_parts.INLINE_MEDIA_REQUEST_MAX_BYTES",
                20 * 1024 * 1024,
            ),
            patch.object(GeminiFilePartFactory, "_inline_limit_for", return_value=100 * 1024 * 1024),
        ):
            factory.build_part(image_a)
            with pytest.raises(
                InvokeBadRequestError, match="exceeds the Gemini inline request limit"
            ):
                factory.build_part(image_b)

    def test_inline_documents_use_100mb_aggregate(self):
        """Documents are capped at 50 MB each but the aggregate for a
        documents-only request is the general 100 MB cap."""
        doc_a = DocumentPromptMessageContent(
            format="pdf",
            base64_data=base64.b64encode(b"a" * 30 * 1024 * 1024).decode(),
            mime_type="application/pdf",
        )
        doc_b = DocumentPromptMessageContent(
            format="pdf",
            base64_data=base64.b64encode(b"b" * 30 * 1024 * 1024).decode(),
            mime_type="application/pdf",
        )
        factory = _factory(mode=GeminiFileMode.INLINE)
        # Each document is under its 50 MB per-file cap; combined (60 MB) is
        # under the 100 MB aggregate, so both must pass.
        factory.build_part(doc_a)
        factory.build_part(doc_b)

    def test_inline_mixed_image_and_document_hit_20mb_aggregate(self):
        """An image in the request switches the aggregate to the 20 MB media
        cap even when the other part is a document."""
        image = ImagePromptMessageContent(
            format="jpeg",
            base64_data=base64.b64encode(b"x" * 15 * 1024 * 1024).decode(),
            mime_type="image/jpeg",
        )
        doc = DocumentPromptMessageContent(
            format="pdf",
            base64_data=base64.b64encode(b"y" * 15 * 1024 * 1024).decode(),
            mime_type="application/pdf",
        )
        factory = _factory(mode=GeminiFileMode.INLINE)
        with (
            patch(
                "models.llm.file_parts.INLINE_MEDIA_REQUEST_MAX_BYTES",
                20 * 1024 * 1024,
            ),
            patch.object(GeminiFilePartFactory, "_inline_limit_for", return_value=100 * 1024 * 1024),
        ):
            factory.build_part(image)
            with pytest.raises(
                InvokeBadRequestError, match="exceeds the Gemini inline request limit"
            ):
                factory.build_part(doc)


class TestCacheIsolation:
    def test_cache_key_differs_by_api_key(self):
        payload = Mock(data=b"same bytes", mime_type="application/pdf")
        factory_a = _factory(api_key="key-a")
        factory_b = _factory(api_key="key-b")
        assert factory_a._cache_key(payload) != factory_b._cache_key(payload)

    def test_api_key_propagated_to_factory_via_build_contents(self):
        """The API key must reach the factory so the cache is isolated per
        credential (two tenants uploading identical bytes do not share URIs)."""
        from dify_plugin.entities.model.message import (
            DocumentPromptMessageContent,
            UserPromptMessage,
        )

        llm = GoogleLargeLanguageModel([])
        mock_client = Mock()
        mock_file = Mock()
        mock_file.uri = "gs://bucket/obj"
        mock_file.mime_type = "application/pdf"
        mock_file.state.name = "ACTIVE"
        mock_client.files.upload.return_value = mock_file

        message = UserPromptMessage(
            content=[
                DocumentPromptMessageContent(
                    format="pdf",
                    base64_data=base64.b64encode(b"doc").decode(),
                    mime_type="application/pdf",
                )
            ]
        )

        factory = None

        from models.llm import file_parts

        original_factory = file_parts.GeminiFilePartFactory

        class SpyFactory(original_factory):
            def __init__(self, *args, **kwargs):
                nonlocal factory
                factory = self
                super().__init__(*args, **kwargs)

        with (
            patch("models.llm.llm.GeminiFilePartFactory", SpyFactory),
            patch("tempfile.NamedTemporaryFile"),
            patch("os.unlink"),
        ):
            llm._build_gemini_contents(
                prompt_messages=[message],
                genai_client=mock_client,
                config=types.GenerateContentConfig(),
                api_key="tenant-key-1",
            )

        assert factory is not None
        assert factory.api_key == "tenant-key-1"


class TestToolSchemaJson:
    def _tool_with_typed_params(self):
        return PromptMessageTool(
            name="search",
            description="Search things",
            parameters={
                "type": "object",
                "properties": {
                    "count": {"type": "integer", "description": "n"},
                    "limit": {"type": "number"},
                    "flag": {"type": "boolean"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "nested": {
                        "type": "object",
                        "properties": {"x": {"type": "integer"}},
                        "required": ["x"],
                    },
                },
                "required": ["count"],
            },
        )

    def test_typed_params_use_parameters_json_schema(self):
        tool = GoogleLargeLanguageModel._convert_tools_to_gemini_tool(
            [self._tool_with_typed_params()]
        )
        decl = tool.function_declarations[0]
        assert decl.parameters is None
        schema = decl.parameters_json_schema
        assert schema["properties"]["count"]["type"] == "integer"
        assert schema["properties"]["tags"]["type"] == "array"
        assert schema["properties"]["tags"]["items"]["type"] == "string"
        assert schema["properties"]["flag"]["type"] == "boolean"

    def test_no_properties_omits_json_schema(self):
        tool = GoogleLargeLanguageModel._convert_tools_to_gemini_tool(
            [
                PromptMessageTool(
                    name="noop",
                    description="",
                    parameters={"type": "object"},
                )
            ]
        )
        decl = tool.function_declarations[0]
        assert decl.parameters is None
        assert decl.parameters_json_schema is None
        # description falls back to the name (REST marks it required)
        assert decl.description == "noop"


class TestInteractionsDocumentBlock:
    @pytest.mark.parametrize(
        "mime,expected",
        [
            ("application/pdf", "document"),
            ("text/csv", "document"),
            (
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "document",
            ),
            ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "document"),
            ("application/vnd.oasis.opendocument.text", "document"),
            ("image/png", "image"),
            ("audio/mp3", "audio"),
            ("video/mp4", "video"),
            ("text/plain", "text"),
            ("application/json", "text"),
            ("application/x-unknown", None),
        ],
    )
    def test_media_block_mapping(self, mime, expected):
        assert _interactions_media_block(mime) == expected


class TestGenericMimeResolution:
    def test_image_with_octet_stream_resolves_via_extension(self):
        image = ImagePromptMessageContent(
            format="png",
            base64_data=base64.b64encode(b"\x89PNG").decode(),
            mime_type="application/octet-stream",
        )
        factory = _factory(mode=GeminiFileMode.INLINE)
        part = factory.build_part(image)
        assert part.inline_data.mime_type == "image/png"

    def test_image_with_uppercase_generic_mime_resolves(self):
        image = ImagePromptMessageContent(
            format="jpeg",
            base64_data=base64.b64encode(b"\xff\xd8\xff").decode(),
            mime_type="APPLICATION/OCTET-STREAM",
        )
        factory = _factory(mode=GeminiFileMode.INLINE)
        part = factory.build_part(image)
        assert part.inline_data.mime_type == "image/jpeg"

    def test_document_format_with_leading_dot_resolves(self):
        doc = DocumentPromptMessageContent(
            format=".docx",
            base64_data=base64.b64encode(b"data").decode(),
            mime_type="application/octet-stream",
        )
        factory = _factory()
        factory.genai_client.files.upload.return_value = _active_file(
            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        )
        with patch("tempfile.NamedTemporaryFile"), patch("os.unlink"):
            part = factory.build_part(doc)
        assert part.file_data.mime_type == (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        )

    def test_code_document_resolves_via_mimetypes(self):
        doc = DocumentPromptMessageContent(
            format="py",
            base64_data=base64.b64encode(b"print(1)").decode(),
            mime_type="",
        )
        factory = _factory()
        factory.genai_client.files.upload.return_value = _active_file(
            mime="text/x-python"
        )
        with patch("tempfile.NamedTemporaryFile"), patch("os.unlink"):
            part = factory.build_part(doc)
        assert part.file_data.mime_type.startswith("text/")


class TestAggregateInlineLimit:
    def test_combined_inline_parts_over_request_limit_raises(self):
        factory = _factory(mode=GeminiFileMode.INLINE)
        with patch("models.llm.file_parts.INLINE_MEDIA_REQUEST_MAX_BYTES", 100):
            part1 = ImagePromptMessageContent(
                format="jpeg",
                base64_data=base64.b64encode(b"x" * 80).decode(),
                mime_type="image/jpeg",
            )
            part2 = ImagePromptMessageContent(
                format="jpeg",
                base64_data=base64.b64encode(b"x" * 80).decode(),
                mime_type="image/jpeg",
            )
            factory.build_part(part1)
            with pytest.raises(InvokeBadRequestError, match="Combined inline file size"):
                factory.build_part(part2)


class TestInteractionsTextFilesFailLoudly:
    def test_text_and_csv_mapping_rules(self):
        """text/* is "text" (cannot be a URI on Interactions), csv is a
        document. The conversion loop raises for text via file_data; that
        behaviour is covered by the mapper contract used by the loop."""
        assert _interactions_media_block("text/plain") == "text"
        assert _interactions_media_block("application/json") == "text"
        assert _interactions_media_block("text/csv") == "document"


class TestSsrFProtection:
    def test_trusted_file_server_url_matching(self):
        """URLs under the operator-configured file-server prefix are trusted;
        same netloc with a different path/port, or external hosts, are not."""
        factory = _factory()
        factory.file_server_url_prefix = "http://dify:5001/files"
        assert factory._is_trusted_file_server_url(
            "http://dify:5001/files/doc.pdf"
        ) is True
        assert factory._is_trusted_file_server_url(
            "http://dify:5001/files/sub/doc.pdf"
        ) is True
        # Same netloc but different port
        assert (
            factory._is_trusted_file_server_url(
                "http://dify:8080/files/doc.pdf"
            )
            is False
        )
        # Same netloc but outside the configured path prefix
        assert (
            factory._is_trusted_file_server_url(
                "http://dify:5001/files_leak/doc.pdf"
            )
            is False
        )
        # External host
        assert (
            factory._is_trusted_file_server_url(
                "https://example.com/files/doc.pdf"
            )
            is False
        )

    def test_private_ip_blocked(self):
        doc = DocumentPromptMessageContent(
            format="pdf",
            url="http://169.254.169.254/latest/meta-data/",
            mime_type="application/pdf",
        )
        factory = _factory()
        with pytest.raises(ValueError, match="Blocked SSRF target"):
            factory.read_payload(doc)

    def test_loopback_blocked(self):
        doc = DocumentPromptMessageContent(
            format="pdf",
            url="http://127.0.0.1:8080/a.pdf",
            mime_type="application/pdf",
        )
        factory = _factory()
        with pytest.raises(ValueError, match="Blocked SSRF target"):
            factory.read_payload(doc)

    def test_redirect_rejected_explicitly(self):
        """A 3xx answer is rejected loudly instead of following the redirect
        (following it would consume the empty/HTML redirect body)."""
        doc = DocumentPromptMessageContent(
            format="pdf",
            url="https://8.8.8.8/a.pdf",
            mime_type="application/pdf",
        )
        factory = _factory()
        with (
            patch.object(
                GeminiFilePartFactory,
                "_resolve_file_url",
                return_value="https://8.8.8.8/a.pdf",
            ),
            patch("requests.get") as mock_get,
        ):
            mock_response = Mock()
            mock_response.status_code = 302
            mock_response.headers = {"location": "https://10.0.0.5/x"}
            mock_response.content = b"<html>Moved</html>"
            mock_response.is_redirect = True
            mock_response.raise_for_status = Mock()
            mock_get.return_value = mock_response
            with pytest.raises(ValueError, match="redirects are not allowed"):
                factory.read_payload(doc)


class TestDownloadLimit:
    def test_oversized_download_rejected(self):
        doc = DocumentPromptMessageContent(
            format="pdf",
            url="https://public.example.com/big.pdf",
            mime_type="application/pdf",
        )
        factory = _factory()
        with (
            patch.object(GeminiFilePartFactory, "_validate_download_host"),
            patch("requests.get") as mock_get,
        ):
            mock_response = Mock()
            mock_response.status_code = 200
            mock_response.headers = {"content-length": "999999999999"}
            mock_response.is_redirect = False
            mock_response.raise_for_status = Mock()
            mock_get.return_value = mock_response
            with pytest.raises(InvokeError, match="download limit"):
                factory.read_payload(doc)


class TestValidateCredentialsImageModel:
    def test_image_model_validation_omits_max_output_tokens(self):
        """Nano Banana image models reject max_output_tokens; credential
        validation for such a model must omit it (now reachable via the
        configurable validate_model credential from #4434)."""
        from unittest.mock import Mock, patch

        from models.llm.llm import GoogleLargeLanguageModel

        llm = GoogleLargeLanguageModel([])
        mock_client = Mock()
        with patch("models.llm.llm.genai.Client", return_value=mock_client):
            llm.validate_credentials(
                model="gemini-nano-banana-2.1",
                credentials={"google_api_key": "test-key"},
            )
        config = mock_client.models.generate_content.call_args.kwargs["config"]
        assert config.max_output_tokens is None

    def test_standard_model_validation_sets_max_output_tokens(self):
        """The non-image branch of credential validation keeps the small
        max_output_tokens cap (cheap ping)."""
        from unittest.mock import Mock, patch

        from models.llm.llm import GoogleLargeLanguageModel

        llm = GoogleLargeLanguageModel([])
        mock_client = Mock()
        with patch("models.llm.llm.genai.Client", return_value=mock_client):
            llm.validate_credentials(
                model="gemini-flash-lite-latest",
                credentials={"google_api_key": "test-key"},
            )
        config = mock_client.models.generate_content.call_args.kwargs["config"]
        assert config.max_output_tokens == 20


class TestBase64DecodedSize:
    def test_padded_and_unpadded_inputs(self):
        from models.llm.file_parts import _base64_decoded_size, base64

        samples = [
            b"hello",
            b"hello world",
            b"x" * 1000,
            b"",
        ]
        for raw in samples:
            encoded = base64.b64encode(raw).decode()
            assert _base64_decoded_size(encoded) == len(raw)
            # unpadded form (no trailing '=')
            assert _base64_decoded_size(encoded.rstrip("=")) == len(raw)

    def test_whitespace_ignored(self):
        from models.llm.file_parts import _base64_decoded_size, base64

        raw = b"payload with spaces"
        encoded = base64.b64encode(raw).decode()
        spaced = " ".join(encoded[i : i + 4] for i in range(0, len(encoded), 4))
        assert _base64_decoded_size(spaced) == len(raw)

    def test_whitespace_between_padding_equals_is_exact(self):
        """Python's permissive base64 decoder tolerates whitespace between the
        padding '=' characters; the size estimator must too (a payload exactly
        at the limit with such whitespace must not be falsely rejected)."""
        from models.llm.file_parts import base64
        from models.llm.file_parts import _base64_decoded_size

        raw = b"x" * 42  # len % 3 == 0 -> no padding needed; use 43 for '='
        raw = b"x" * 43  # one '=' padding
        encoded = base64.b64encode(raw).decode()
        assert encoded.endswith("=")
        spaced = encoded[:-1] + " \n="  # whitespace between last char and '='
        assert base64.b64decode(spaced) == raw  # decoder tolerates it
        assert _base64_decoded_size(spaced) == len(raw)


class TestPreDecodeLimitCheck:
    def test_base64_payload_rejected_before_decode(self):
        """An oversized base64 payload must be rejected without materializing
        the decoded bytes (b64decode is only called for in-limit payloads)."""
        docx = DocumentPromptMessageContent(
            format="docx",
            base64_data=base64.b64encode(b"x" * 4096).decode(),
            mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        factory = _factory(mode=GeminiFileMode.INLINE)
        with (
            patch("models.llm.file_parts.INLINE_DOCUMENT_MAX_BYTES", 1024),
            patch("models.llm.file_parts.base64.b64decode") as mock_decode,
        ):
            with pytest.raises(
                InvokeBadRequestError, match="exceeds the Gemini inline limit"
            ):
                factory.build_part(docx)
        mock_decode.assert_not_called()

    def test_boundary_payload_not_falsely_rejected(self):
        """A payload exactly at the per-modality limit must pass the pre-check
        (no false positive from the encoded-length approximation)."""
        image = ImagePromptMessageContent(
            format="jpeg",
            base64_data=base64.b64encode(b"x" * 1024).decode(),
            mime_type="image/jpeg",
        )
        factory = _factory(mode=GeminiFileMode.INLINE)
        with patch("models.llm.file_parts.INLINE_IMAGE_MAX_BYTES", 1024):
            part = factory.build_part(image)
        assert part.inline_data is not None


class TestDownloadStopsAtModalityLimit:
    def test_download_stops_before_exceeding_inline_limit(self):
        """In inline mode the download must be bounded by the effective
        per-modality limit, not the 100 MiB global cap."""
        image = ImagePromptMessageContent(
            format="jpeg",
            url="https://8.8.8.8/big.jpg",
            mime_type="image/jpeg",
        )
        factory = _factory(mode=GeminiFileMode.INLINE)
        with (
            patch.object(GeminiFilePartFactory, "_validate_download_host"),
            patch("requests.get") as mock_get,
        ):
            from models.llm.file_parts import INLINE_IMAGE_MAX_BYTES

            chunk = b"x" * 64 * 1024
            keep_chunks = (
                INLINE_IMAGE_MAX_BYTES // len(chunk) + 1
            )  # enough to exceed once accumulated

            def gen():
                for _ in range(keep_chunks):
                    yield chunk

            mock_response = Mock()
            mock_response.status_code = 200
            mock_response.headers = {}
            mock_response.is_redirect = False
            mock_response.raise_for_status = Mock()

            def stream(chunk_size=64 * 1024, **_kwargs):
                for _ in range(keep_chunks):
                    yield chunk

            mock_response.iter_content = stream
            # A real response exposes an iterable; make the fallback to
            # .content (mock) impossible so the streaming path is exercised.
            mock_response.content = None
            mock_get.return_value = mock_response
            with patch("models.llm.file_parts.INLINE_IMAGE_MAX_BYTES", 1024):
                with pytest.raises(InvokeError, match="download limit"):
                    factory.read_payload(image)
