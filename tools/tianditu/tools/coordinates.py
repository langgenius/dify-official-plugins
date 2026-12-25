def get_coordinates(payload: object) -> str | None:
    """Return the longitude,latitude pair used by map and POI requests."""
    location = payload.get("location") if isinstance(payload, dict) else None
    if not isinstance(location, dict):
        return None
    lon, lat = location.get("lon"), location.get("lat")
    if lon is None or lat is None or not str(lon).strip() or not str(lat).strip():
        return None
    return f"{lon},{lat}"
