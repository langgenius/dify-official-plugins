from unittest.mock import patch

import pandas as pd
import pytest

from tools.analytics import YahooFinanceAnalyticsTool


@pytest.mark.parametrize("rows", [1, 7, 15, 16, 29, 30, 44])
def test_analytics_balances_segments_and_covers_each_row_once(rows):
    dates = pd.bdate_range("2025-01-01", periods=rows)
    frame = pd.DataFrame(
        {
            (field, "TEST"): range(rows)
            for field in ("Open", "High", "Low", "Close", "Volume")
        },
        index=dates,
    )
    tool = YahooFinanceAnalyticsTool.from_credentials({})
    with patch("tools.analytics.download", return_value=frame):
        (message,) = tool.invoke({"symbol": "TEST"})

    segments = message.message.json_object["analytics"]
    assert len(segments) == min(rows, 15)
    sizes = []
    cursor = 0
    for segment in segments:
        assert segment["Start Date"] == dates[cursor].strftime("%Y-%m-%d")
        end = dates.get_loc(pd.Timestamp(segment["End Date"]))
        assert end >= cursor
        assert segment["Average Close"] == (cursor + end) / 2
        sizes.append(end - cursor + 1)
        cursor = end + 1
    assert cursor == rows
    assert max(sizes) - min(sizes) <= 1
