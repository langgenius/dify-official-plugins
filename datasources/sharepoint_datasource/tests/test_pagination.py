import pytest
from datasources.utils import graph_utils

BASE_URL = "https://graph.microsoft.com/v1.0"


class FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._payload = payload
        self.status_code = 200
        self.text = "ok"

    def json(self) -> dict:
        return self._payload


class FakeGraph:
    """Serves canned Graph pages and records every request."""

    def __init__(self, pages: dict[str, dict]) -> None:
        self.pages = pages
        self.calls: list[dict] = []

    def get(self, url: str, **kwargs) -> FakeResponse:
        self.calls.append({"url": url, **kwargs})
        key = url if kwargs.get("params") is None else "first"
        return FakeResponse(self.pages[key])


def _install(monkeypatch, pages: dict[str, dict]) -> FakeGraph:
    graph = FakeGraph(pages)
    monkeypatch.setattr(graph_utils.requests, "get", graph.get)
    return graph


def _names(response) -> list[str]:
    return [file.name for file in response.result[0].files]


@pytest.mark.parametrize("resource", ["sites", "groups"])
def test_list_all_resources_follows_next_link(monkeypatch, resource):
    next_link = f"{BASE_URL}/{resource}?$top=2&$skiptoken=TOKEN1"
    graph = _install(
        monkeypatch,
        {
            "first": {
                "value": [{"id": "a", "displayName": "Site A"}, {"id": "b", "displayName": "Site B"}],
                "@odata.nextLink": next_link,
            },
            next_link: {"value": [{"id": "c", "displayName": "Site C"}, {"id": "d", "displayName": "Site D"}]},
        },
    )

    first = graph_utils.list_all_resources(BASE_URL, resource, {}, 2, {}, "bucket")
    bucket = first.result[0]
    assert _names(first) == ["Site A", "Site B"]
    assert bucket.is_truncated is True
    assert bucket.next_page_parameters == {"next_link": next_link}

    second = graph_utils.list_all_resources(BASE_URL, resource, {}, 2, bucket.next_page_parameters, "bucket")
    assert _names(second) == ["Site C", "Site D"]
    assert second.result[0].is_truncated is False
    assert second.result[0].next_page_parameters == {}
    assert graph.calls[1]["url"] == next_link
    assert graph.calls[1].get("params") is None


@pytest.mark.parametrize("item_id", ["", "folder-id"])
def test_browse_drive_follows_next_link(monkeypatch, item_id):
    parent = "root" if not item_id else f"items/{item_id}"
    next_link = f"{BASE_URL}/sites/site-id/drive/{parent}/children?$top=2&$skiptoken=TOKEN1"
    graph = _install(
        monkeypatch,
        {
            "first": {
                "value": [{"id": "1", "name": "a.docx", "size": 10, "file": {}}],
                "@odata.nextLink": next_link,
            },
            next_link: {"value": [{"id": "2", "name": "Folder B", "folder": {}}]},
        },
    )

    first = graph_utils.browse_drive(BASE_URL, "sites", "site-id", item_id, {}, 2, {}, "bucket")
    assert first.result[0].next_page_parameters == {"next_link": next_link}

    second = graph_utils.browse_drive(
        BASE_URL, "sites", "site-id", item_id, {}, 2, first.result[0].next_page_parameters, "bucket"
    )
    assert _names(second) == ["Folder B"]
    assert graph.calls[1]["url"] == next_link
    assert second.result[0].is_truncated is False


def test_no_next_link_means_not_truncated(monkeypatch):
    _install(monkeypatch, {"first": {"value": [{"id": "a", "displayName": "Site A"}]}})

    response = graph_utils.list_all_resources(BASE_URL, "sites", {}, 2, {}, "bucket")

    assert response.result[0].is_truncated is False
    assert response.result[0].next_page_parameters == {}


@pytest.mark.parametrize(
    "next_link",
    [
        "https://attacker.example/v1.0/sites?$skiptoken=TOKEN1",
        "http://graph.microsoft.com/v1.0/sites?$skiptoken=TOKEN1",
        "https://graph.microsoft.com.attacker.example/v1.0/sites?$skiptoken=TOKEN1",
        "https://graph.microsoft.com/beta/sites?$skiptoken=TOKEN1",
        "//attacker.example/v1.0/sites",
        "not a url",
    ],
)
def test_foreign_next_link_is_rejected_before_any_request(monkeypatch, next_link):
    graph = _install(monkeypatch, {})
    headers = {"Authorization": "Bearer x"}
    page = {"next_link": next_link}

    with pytest.raises(ValueError, match="continuation"):
        graph_utils.list_all_resources(BASE_URL, "sites", headers, 2, page, "b")
    with pytest.raises(ValueError, match="continuation"):
        graph_utils.browse_drive(BASE_URL, "sites", "site-id", "", headers, 2, page, "b")

    assert graph.calls == []


def test_legacy_skip_parameter_restarts_from_first_page(monkeypatch):
    graph = _install(monkeypatch, {"first": {"value": [{"id": "a", "displayName": "Site A"}]}})

    response = graph_utils.list_all_resources(BASE_URL, "sites", {}, 2, {"skip": 10}, "bucket")

    assert _names(response) == ["Site A"]
    assert "$skip" not in graph.calls[0]["params"]
