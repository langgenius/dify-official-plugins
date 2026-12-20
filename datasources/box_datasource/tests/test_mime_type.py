import mimetypes

import pytest
from datasources.box import BoxDataSource

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"


@pytest.fixture
def no_system_mime_database(monkeypatch):
    """Python's built-in table only, as on a runtime without /etc/mime.types."""
    monkeypatch.setattr(mimetypes, "guess_type", mimetypes.MimeTypes(filenames=()).guess_type)


def _mime_type(filename: str) -> str:
    return BoxDataSource(runtime=None, session=None)._get_mime_type_from_filename(filename)


@pytest.mark.parametrize(
    ("filename", "expected"),
    [("Report.docx", DOCX), ("Budget.XLSX", XLSX), ("Roadmap.pptx", PPTX)],
)
def test_office_files_without_system_mime_database(no_system_mime_database, filename: str, expected: str) -> None:
    assert _mime_type(filename) == expected


def test_known_and_unknown_extensions_are_unchanged(no_system_mime_database) -> None:
    assert _mime_type("Handbook.pdf") == "application/pdf"
    assert _mime_type("data.unknown") == "application/octet-stream"
