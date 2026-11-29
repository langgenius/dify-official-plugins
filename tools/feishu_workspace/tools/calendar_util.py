from tools.feishu_client import FeishuError, feishu_request


def primary_calendar_id(ctx) -> str:
    data = feishu_request(ctx, "POST", "/open-apis/calendar/v4/calendars/primary")
    for entry in data.get("calendars") or []:
        calendar_id = (entry.get("calendar") or {}).get("calendar_id")
        if calendar_id:
            return calendar_id
    raise FeishuError("No primary calendar was found for this account.")
