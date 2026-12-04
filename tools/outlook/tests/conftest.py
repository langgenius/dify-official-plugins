import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parents[1]

if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))


@pytest.fixture(autouse=True)
def _clear_token_cache():
    from tools import graph_client

    graph_client._token_cache.clear()
    yield
    graph_client._token_cache.clear()


@pytest.fixture(params=["empty", "error", "timeout"])
def failing_storage(request):
    from dify_plugin.invocations.storage import StorageInvocation

    class FailingStorage(StorageInvocation):
        def _backwards_invoke(self, *args, **kwargs):
            chunks = []
            if request.param == "error":
                chunks = [
                    SimpleNamespace(
                        data={
                            "backwards_request_id": "storage-request",
                            "event": "error",
                            "message": "private-storage-detail",
                            "data": None,
                        }
                    )
                ]
            elif request.param == "timeout":
                chunks = [None]
            return self._line_converter_wrapper(iter(chunks), dict)

    return FailingStorage(SimpleNamespace(max_invocation_timeout=1))
