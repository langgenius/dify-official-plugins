import mimetypes
from types import SimpleNamespace

import datasources.azure_blob as azure_blob_module
import pytest
from datasources.azure_blob import AzureBlobDataSource
from dify_plugin.entities.datasource import DatasourceRuntime

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
GENERIC = "application/octet-stream"


@pytest.fixture
def no_system_mime_database(monkeypatch):
    """Python's built-in table only, as on a runtime without /etc/mime.types."""
    monkeypatch.setattr(mimetypes, "guess_type", mimetypes.MimeTypes(filenames=()).guess_type)


def _datasource(credentials: dict | None = None) -> AzureBlobDataSource:
    runtime = DatasourceRuntime(credentials=credentials or {}, user_id=None, session_id=None)
    return AzureBlobDataSource(runtime=runtime, session=None)


def _content_type(blob_name: str, stored: str | None) -> str:
    return _datasource()._get_content_type(blob_name, SimpleNamespace(content_type=stored))


@pytest.mark.parametrize(
    ("blob_name", "stored", "expected"),
    [
        # uploaded without a content type: Azure stores the generic default
        ("reports/Quarterly Report.docx", GENERIC, DOCX),
        ("Handbook.pdf", GENERIC, "application/pdf"),
        ("data.unknown", GENERIC, GENERIC),
        # no content type at all
        ("Quarterly Report.docx", None, DOCX),
        # a specific content type stored on the blob is kept
        ("Quarterly Report.docx", "application/pdf", "application/pdf"),
    ],
)
def test_content_type(no_system_mime_database, blob_name: str, stored: str | None, expected: str) -> None:
    assert _content_type(blob_name, stored) == expected


def test_sas_download_does_not_trust_the_generic_content_type(no_system_mime_database, monkeypatch) -> None:
    class FakeResponse:
        headers = {"Content-Type": GENERIC, "Content-Length": "10"}
        content = b"file-bytes"

        def __enter__(self):
            return self

        def __exit__(self, *exc_info) -> None:
            return None

        def raise_for_status(self) -> None:
            return None

    monkeypatch.setattr(azure_blob_module.requests, "get", lambda *args, **kwargs: FakeResponse())
    datasource = _datasource({"auth_method": "sas_token", "account_name": "account", "sas_token": "sv=1"})

    messages = list(datasource._download_via_sas_http("documents", "reports/Quarterly Report.docx"))

    assert [message.meta["mime_type"] for message in messages] == [DOCX]
