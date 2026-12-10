from dify_plugin import Tool
from tools.base_util import table_path
from tools.common import FeishuTool, json_param
from tools.feishu_client import feishu_request, page_size


class SearchBaseRecordsTool(FeishuTool, Tool):
    def run(self, ctx, p):
        path, view_from_url = table_path(p)
        body = {}
        view_id = str(p.get("view_id") or "").strip() or view_from_url
        if view_id:
            body["view_id"] = view_id
        fields = [f.strip() for f in str(p.get("field_names") or "").split(",") if f.strip()]
        if fields:
            body["field_names"] = fields
        if str(p.get("filter") or "").strip():
            body["filter"] = json_param(p["filter"], "filter", dict)
        data = feishu_request(ctx, "POST", f"{path}/records/search",
                              params={"page_size": page_size(p, 20, 500), "page_token": p.get("page_token")}, json_body=body)
        items = [{"record_id": r.get("record_id", ""), "fields": r.get("fields") or {}} for r in data.get("items") or []]
        yield from self.done(
            f"{len(items)} record(s)" + (f" of {data['total']}" if data.get("total") is not None else "")
            + (" (more available: pass page_token)." if data.get("has_more") else "."),
            {"items": items, "page_token": data.get("page_token", ""), "has_more": bool(data.get("has_more"))},
            items=items, page_token=data.get("page_token") or "", has_more=bool(data.get("has_more")),
        )
