from unittest.mock import patch

import pytest

from tools.tavily_search import TavilySearchTool
from tools.utils import process_favicons, process_images


@pytest.mark.parametrize(
    "path, image_name, favicon_name",
    [
        ("assets/logo.png?next=/other/icon.jpg", "logo.png", "logo.png"),
        ("assets/logo.png#preview", "logo.png", "logo.png"),
        ("assets/?source=/other/icon.jpg", "image_0.png", "favicon_0.png"),
        ("assets/logo.png?v=2", "logo.png", "logo.png"),
    ],
)
def test_media_filenames_use_only_url_path(path, image_name, favicon_name):
    tool = TavilySearchTool.from_credentials({})
    url = f"https://example.test/{path}"
    with patch("tools.utils.requests.get") as get:
        get.return_value.headers = {"Content-Type": "image/png; charset=binary"}
        get.return_value.content = b"image"
        (image,) = process_images(tool, [url])
        (favicon,) = process_favicons(tool, [{"favicon": url}])

    assert image.meta["filename"] == image_name
    assert favicon.meta["filename"] == favicon_name
    assert [call.args[0] for call in get.call_args_list] == [url, url]
