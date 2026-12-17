from dify_plugin import Tool
from tools.base_util import table_path
from tools.common import FeishuTool, json_param
from tools.feishu_client import feishu_request


class CreateBaseRecordTool(FeishuTool, Tool):
    def run(self, ctx, p):
        path, _ = table_path(p)
        fields = json_param(p.get("fields"), "fields", dict)
        record = feishu_request(ctx, "POST", f"{path}/records", json_body={"fields": fields}).get("record") or {}
        yield from self.done(f"Created record {record.get('record_id', '')}.",
                             {"record_id": record.get("record_id", ""), "fields": record.get("fields") or {}},
                             record_id=record.get("record_id") or "")
