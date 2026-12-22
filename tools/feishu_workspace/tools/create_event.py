from dify_plugin import Tool
from tools.calendar_util import primary_calendar_id
from tools.common import FeishuTool, iso, parse_time
from tools.feishu_client import FeishuError, feishu_request, require, segment


class CreateEventTool(FeishuTool, Tool):
    def run(self, ctx, p):
        summary, start_text, end_text = require(p, "summary", "start_time", "end_time")
        tz = p.get("timezone")
        start, end = parse_time(start_text, tz), parse_time(end_text, tz)
        if end <= start:
            raise FeishuError("end_time must be after start_time.")
        calendar_id = str(p.get("calendar_id") or "").strip() or primary_calendar_id(ctx)
        body = {"summary": summary, "start_time": {"timestamp": str(start)}, "end_time": {"timestamp": str(end)},
                "need_notification": True}
        if str(p.get("description") or "").strip():
            body["description"] = str(p["description"])
        if str(p.get("location") or "").strip():
            body["location"] = {"name": str(p["location"])}
        cal = segment(calendar_id)
        event = feishu_request(ctx, "POST", f"/open-apis/calendar/v4/calendars/{cal}/events", json_body=body).get("event") or {}
        event_id = event.get("event_id", "")
        attendees = [a.strip() for a in str(p.get("attendee_open_ids") or "").split(",") if a.strip()]
        if attendees:
            feishu_request(
                ctx, "POST", f"/open-apis/calendar/v4/calendars/{cal}/events/{segment(event_id)}/attendees",
                params={"user_id_type": "open_id"},
                json_body={"attendees": [{"type": "user", "user_id": a} for a in attendees], "need_notification": True},
            )
        yield from self.done(
            f"Created '{summary}' from {iso(start, tz)} to {iso(end, tz)}"
            + (f" and invited {len(attendees)} attendee(s)." if attendees else "."),
            {"event_id": event_id, "calendar_id": calendar_id, "app_link": event.get("app_link", "")},
            event_id=event_id, calendar_id=calendar_id, app_link=event.get("app_link") or "",
        )
