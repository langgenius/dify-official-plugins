from unittest.mock import MagicMock, patch

from dify_plugin.entities.tool import ToolRuntime

from tools.videos import YoutubeVideosAnalyticsTool


def _make_tool(credentials: dict[str, object] | None = None) -> YoutubeVideosAnalyticsTool:
    return YoutubeVideosAnalyticsTool(
        runtime=ToolRuntime(
            credentials={} if credentials is None else credentials,
            user_id="test",
            session_id="test",
        ),
        session=None,
    )


@patch("tools.videos.build")
def test_empty_channel_returns_early_without_api_call(mock_build: MagicMock) -> None:
    tool = _make_tool({"google_api_key": "test-key"})
    messages = list(tool.invoke({"channel": ""}))
    assert [m.message.text for m in messages] == ["Please input symbol"]
    mock_build.assert_not_called()


@patch("tools.videos.build")
def test_missing_api_key_returns_early_without_key_error(mock_build: MagicMock) -> None:
    for credentials in ({}, {"google_api_key": ""}):
        mock_build.reset_mock()
        tool = _make_tool(credentials)
        messages = list(tool.invoke({"channel": "Example"}))
        assert [m.message.text for m in messages] == ["Please input api key"]
        mock_build.assert_not_called()


@patch("tools.videos.build")
def test_channel_not_found_returns_message_instead_of_index_error(mock_build: MagicMock) -> None:
    youtube = mock_build.return_value
    youtube.search.return_value.list.return_value.execute.return_value = {"items": []}

    tool = _make_tool({"google_api_key": "test-key"})
    messages = list(tool.invoke({"channel": "MissingChannel"}))
    assert [m.message.text for m in messages] == ["Channel 'MissingChannel' not found"]


@patch("tools.videos.build")
def test_extract_video_data_handles_missing_video_details_and_view_count(
    mock_build: MagicMock,
) -> None:
    youtube = mock_build.return_value
    youtube.search.return_value.list.return_value.execute.side_effect = [
        {"items": [{"id": {"channelId": "chan-1"}}]},
        {
            "items": [
                {"id": {"videoId": "vid-ok"}},
                {"id": {"videoId": "vid-missing"}},
                {"id": {"videoId": "vid-no-views"}},
            ]
        },
    ]
    youtube.videos.return_value.list.return_value.execute.side_effect = [
        {"items": [{"snippet": {"title": "Normal"}, "statistics": {"viewCount": "42"}}]},
        {"items": []},
        {"items": [{"snippet": {"title": "Hidden Stats"}, "statistics": {}}]},
    ]

    tool = _make_tool({"google_api_key": "test-key"})
    messages = list(
        tool.invoke(
            {
                "channel": "Example",
                "start_date": "2024-01-01",
                "end_date": "2024-12-31",
            }
        )
    )
    assert [m.message.text for m in messages] == [
        str([{"Title": "Normal", "Views": "42"}, {"Title": "Hidden Stats", "Views": "0"}])
    ]
