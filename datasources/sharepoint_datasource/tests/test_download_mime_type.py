from datasources.utils import graph_utils

DOCX_MIME_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


class FakeResponse:
    def __init__(self, payload: dict | None = None, content: bytes = b"") -> None:
        self._payload = payload
        self.content = content
        self.status_code = 200
        self.text = "ok"

    def json(self) -> dict:
        return self._payload


def _download(monkeypatch, metadata: dict, guessed_mime_type: str) -> str:
    def fake_get(url: str, **kwargs) -> FakeResponse:
        if url.endswith("/content"):
            return FakeResponse(content=b"file-bytes")
        return FakeResponse(payload=metadata)

    monkeypatch.setattr(graph_utils.requests, "get", fake_get)

    _, _, mime_type = graph_utils.download_file(
        "https://graph.microsoft.com/v1.0", "sites", "site-id/item-id", {}, lambda _: guessed_mime_type
    )
    return mime_type


def test_uses_graph_mime_type_when_filename_guess_fails(monkeypatch) -> None:
    metadata = {"id": "item-id", "name": "report.docx", "file": {"mimeType": DOCX_MIME_TYPE}}

    assert _download(monkeypatch, metadata, "application/octet-stream") == DOCX_MIME_TYPE


def test_keeps_mime_type_guessed_from_filename(monkeypatch) -> None:
    metadata = {"id": "item-id", "name": "notes.md", "file": {"mimeType": "application/octet-stream"}}

    assert _download(monkeypatch, metadata, "text/markdown") == "text/markdown"


def test_keeps_octet_stream_when_graph_has_no_mime_type(monkeypatch) -> None:
    metadata = {"id": "item-id", "name": "data.unknown", "file": {}}

    assert _download(monkeypatch, metadata, "application/octet-stream") == "application/octet-stream"
