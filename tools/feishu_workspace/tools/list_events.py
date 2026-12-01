from dify_plugin import Tool
import time

from tools.calendar_util import primary_calendar_id
from tools.common import FeishuTool, iso, parse_time
from tools.feishu_client import FeishuError, feishu_request, segment

_MAX_RANGE = 40 * 24 * 3600


def _when(value: dict, tz: str | None) -> str:
    if (value or {}).get("timestamp"):
        return iso(value["timestamp"], tz)
    return (value or {}).get("date", "")


class ListEventsTool(FeishuTool, Tool):
    def run(self, ctx, p):
        tz = p.get("timezone")
        start = parse_time(p["start_time"], tz) if str(p.get("start_time") or "").strip() else int(time.time())
        end = parse_time(p["end_time"], tz) if str(p.get("end_time") or "").strip() else start + 7 * 24 * 3600
        if end <= start:
            raise FeishuError("end_time must be after start_time.")
        if end - start > _MAX_RANGE:
            raise FeishuError("Feishu returns at most 40 days of events at a time; narrow the range.")
        calendar_id = str(p.get("calendar_id") or "").strip() or primary_calendar_id(ctx)
        data = feishu_request(ctx, "GET", f"/open-apis/calendar/v4/calendars/{segment(calendar_id)}/events/instance_view",
                              params={"start_time": start, "end_time": end})
        items = [
            {"event_id": e.get("event_id", ""), "summary": e.get("summary", ""), "start": _when(e.get("start_time"), tz),
             "end": _when(e.get("end_time"), tz), "location": (e.get("location") or {}).get("name", ""),
             "status": e.get("status", "")}
            for e in data.get("items") or [] if e.get("status") != "cancelled"
        ]
        items.sort(key=lambda e: e["start"])
        lines = [f"- {e['start']} → {e['end']}: {e['summary'] or '(no title)'}" for e in items]
        yield from self.done(
            (f"{len(items)} event(s) between {iso(start, tz)} and {iso(end, tz)}:\n" + "\n".join(lines))
            if items else f"No events between {iso(start, tz)} and {iso(end, tz)}.",
            {"calendar_id": calendar_id, "items": items},
            calendar_id=calendar_id, items=items,
        )
