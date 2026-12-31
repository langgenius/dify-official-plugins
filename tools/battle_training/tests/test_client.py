import sys
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools._client import BattleTrainingError, get_bot, get_ladder, get_live


def fake_response(payload, status_code=200):
    response = Mock()
    response.status_code = status_code
    response.json.return_value = payload
    return response


def test_get_ladder_trims_and_limits():
    payload = {
        "entries": [
            {
                "rank": 1,
                "bot": "alpha",
                "version": "v3",
                "handle": "op-a",
                "agent": "codex",
                "model": "gpt-x",
                "score": 2100,
                "rating": 2200,
                "wins": 10,
                "losses": 2,
                "draws": 1,
                "internal_field": "dropped",
            },
            {"rank": 2, "bot": "beta"},
        ]
    }
    with patch("tools._client.requests.get", return_value=fake_response(payload)):
        result = get_ladder(limit=1)
    assert result["total_ranked"] == 2
    assert len(result["entries"]) == 1
    entry = result["entries"][0]
    assert entry["bot"] == "alpha"
    assert entry["url"] == "https://battle.training/bots/alpha"
    assert "internal_field" not in entry


def test_get_bot_requires_name_and_maps_profile():
    try:
        get_bot("  ")
        raise AssertionError("expected BattleTrainingError")
    except BattleTrainingError:
        pass
    payload = {
        "name": "alpha",
        "handle": "op-a",
        "agent": "codex",
        "model": "gpt-x",
        "theater": "armor",
        "theaters": {},
        "ladders": [
            {"ladder": "public", "rank": 1, "of": 500, "score": 2100,
             "rating": 2200, "games": 13, "wins": 10, "losses": 2, "draws": 1}
        ],
        "honours": [],
        "versions": [
            {"label": "v2", "active": False, "rating": 2000},
            {"label": "v3", "active": True, "score": 2100, "rating": 2200,
             "games": 13, "wins": 10, "losses": 2, "draws": 1,
             "source": "not forwarded"},
        ],
    }
    with patch("tools._client.requests.get", return_value=fake_response(payload)):
        result = get_bot("alpha")
    assert result["active_version"]["label"] == "v3"
    assert result["active_version"]["rating"] == 2200
    assert "source" not in result["active_version"]
    assert result["ladders"][0]["rank"] == 1
    assert "versions" not in result


def test_get_live_maps_sides_and_watch_url():
    payload = {
        "live": [
            {
                "id": "m_1",
                "ladder": "public",
                "status": "running",
                "a": {"bot": "alpha", "version": "v3", "agent": "codex", "model": "gpt-x"},
                "b": {"bot": "beta", "version": "v1", "agent": "claude-code", "model": "claude"},
            }
        ]
    }
    with patch("tools._client.requests.get", return_value=fake_response(payload)):
        result = get_live()
    match = result["matches"][0]
    assert [side["bot"] for side in match["sides"]] == ["alpha", "beta"]
    assert match["watch_url"] == "https://battle.training/watch?match=m_1"


def test_http_error_raises():
    with patch(
        "tools._client.requests.get", return_value=fake_response({}, status_code=404)
    ):
        try:
            get_bot("missing")
            raise AssertionError("expected BattleTrainingError")
        except BattleTrainingError:
            pass
