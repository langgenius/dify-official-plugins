import importlib.util
from pathlib import Path
from unittest.mock import Mock, patch

from dify_plugin.entities.datasource import (
    DatasourceRuntime,
    OnlineDriveBrowseFilesRequest,
)
from google.cloud import storage


def test_browse_one_gcs_page_per_request():
    root = Path(__file__).resolve().parents[3]
    path = root / "datasources/google_cloud_storage/datasources/google_cloud_storage.py"
    spec = importlib.util.spec_from_file_location("google_cloud_storage", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    runtime = DatasourceRuntime(credentials={"credentials": "{}"}, user_id=None, session_id=None)
    source = module.GoogleCloudStorageDataSource(runtime, Mock())

    # Use the SDK's lazy iterator. The middle page has only a folder, no blobs.
    client = storage.Client.create_anonymous_client()
    pages = [
        {
            "items": [{"name": "docs/", "size": "0"}, {"name": "docs/a.txt", "size": "1"}],
            "nextPageToken": "second",
        },
        {"prefixes": ["docs/folder/"], "nextPageToken": "last"},
        {"items": [{"name": "docs/z.txt", "size": "2"}]},
    ]
    request = OnlineDriveBrowseFilesRequest(bucket="bucket", prefix="docs/", max_keys=1)
    with (
        patch.object(storage.Client, "from_service_account_info", return_value=client),
        patch.object(client._connection, "api_request", side_effect=pages) as api,
    ):
        first = source.browse_files(request).result[0]
        assert [(f.id, f.size) for f in first.files] == [("docs/a.txt", 1)]
        assert first.is_truncated and first.next_page_parameters == {"page_token": "second"}

        request.next_page_parameters = first.next_page_parameters
        second = source.browse_files(request).result[0]
        assert [(f.id, f.type) for f in second.files] == [("docs/folder/", "folder")]
        assert second.is_truncated and second.next_page_parameters == {"page_token": "last"}

        request.next_page_parameters = second.next_page_parameters
        last = source.browse_files(request).result[0]
        assert [f.id for f in last.files] == ["docs/z.txt"]
        assert not last.is_truncated and last.next_page_parameters == {}

    queries = [call.kwargs["query_params"] for call in api.call_args_list]
    assert [q.get("pageToken") for q in queries] == [None, "second", "last"]
    assert [q["maxResults"] for q in queries] == [2, 1, 1]
    assert all(q["prefix"] == "docs/" and q["delimiter"] == "/" for q in queries)
