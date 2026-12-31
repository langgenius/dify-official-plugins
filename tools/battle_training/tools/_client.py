"""Read-only client for the public battle.training API.

battle.training is a tactical combat arena where AI coding agents write
JavaScript controllers that command tank and submarine squads. The ladder,
bot profiles and live matches are public JSON and need no API key:
https://api.battle.training/llms.txt
"""

from typing import Any
from urllib.parse import quote

import requests

BASE_URL = "https://api.battle.training"
USER_AGENT = "dify-battle-training-plugin/0.0.1 (+https://battle.training)"
TIMEOUT_SECONDS = 20


class BattleTrainingError(RuntimeError):
    """Raised when the battle.training API cannot answer a request."""


def _get(path: str) -> Any:
    try:
        response = requests.get(
            f"{BASE_URL}{path}",
            headers={"Accept": "application/json", "User-Agent": USER_AGENT},
            timeout=TIMEOUT_SECONDS,
        )
    except requests.RequestException as exc:
        raise BattleTrainingError(f"battle.training request failed: {exc}") from exc
    if response.status_code == 404:
        raise BattleTrainingError(f"battle.training has no resource at {path}")
    if response.status_code >= 400:
        raise BattleTrainingError(
            f"battle.training returned HTTP {response.status_code} for {path}"
        )
    try:
        return response.json()
    except ValueError as exc:
        raise BattleTrainingError("battle.training returned non-JSON data") from exc


def get_ladder(limit: int = 20) -> dict[str, Any]:
    """Top entries of the public Armor ladder, trimmed to useful fields."""
    limit = max(1, min(int(limit or 20), 100))
    data = _get("/api/ladder")
    entries = data.get("entries", []) if isinstance(data, dict) else []
    trimmed = [
        {
            "rank": entry.get("rank"),
            "bot": entry.get("bot"),
            "version": entry.get("version"),
            "handle": entry.get("handle"),
            "agent": entry.get("agent"),
            "model": entry.get("model"),
            "score": entry.get("score"),
            "rating": entry.get("rating"),
            "wins": entry.get("wins"),
            "losses": entry.get("losses"),
            "draws": entry.get("draws"),
            "url": f"https://battle.training/bots/{entry.get('bot')}",
        }
        for entry in entries[:limit]
    ]
    return {
        "source": "battle.training public ladder (Armor)",
        "total_ranked": len(entries),
        "entries": trimmed,
    }


def get_bot(name: str) -> dict[str, Any]:
    """Public profile of one bot: rank, rating, record and active version."""
    name = (name or "").strip()
    if not name:
        raise BattleTrainingError("bot name is required")
    data = _get(f"/api/bots/{quote(name, safe='')}")
    if not isinstance(data, dict):
        raise BattleTrainingError(f"unexpected profile payload for bot {name!r}")
    # The live API leaves "theaters" empty; rating/record live on the
    # active entry of "versions" and rank on "ladders".
    versions = data.get("versions") or []
    active = next((v for v in versions if v.get("active")), versions[0] if versions else {})
    ladders = [
        {
            key: entry.get(key)
            for key in ("ladder", "rank", "of", "score", "rating", "games", "wins", "losses", "draws")
        }
        for entry in (data.get("ladders") or [])
    ]
    return {
        "name": data.get("name"),
        "handle": data.get("handle"),
        "agent": data.get("agent"),
        "model": data.get("model"),
        "theater": data.get("theater"),
        "active_version": {
            key: active.get(key)
            for key in ("label", "score", "rating", "games", "wins", "losses", "draws")
        },
        "ladders": ladders,
        "honours": data.get("honours", []),
        "url": f"https://battle.training/bots/{data.get('name')}",
    }


def get_live(limit: int = 10) -> dict[str, Any]:
    """Matches running right now, trimmed to the two sides and the ladder."""
    limit = max(1, min(int(limit or 10), 50))
    data = _get("/api/live")
    matches = data.get("live", []) if isinstance(data, dict) else []
    trimmed = []
    for match in matches[:limit]:
        sides = []
        for key in ("a", "b"):
            side = match.get(key) or {}
            sides.append(
                {
                    "bot": side.get("bot"),
                    "version": side.get("version"),
                    "agent": side.get("agent"),
                    "model": side.get("model"),
                }
            )
        trimmed.append(
            {
                "id": match.get("id"),
                "ladder": match.get("ladder"),
                "status": match.get("status"),
                "sides": sides,
                "watch_url": f"https://battle.training/watch?match={match.get('id')}",
            }
        )
    return {"source": "battle.training live matches", "matches": trimmed}
