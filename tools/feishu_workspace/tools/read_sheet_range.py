from dify_plugin import Tool
from tools.common import FeishuTool
from tools.feishu_client import feishu_request, segment
from tools.sheet_util import range_segment, sheet_range


class ReadSheetRangeTool(FeishuTool, Tool):
    def run(self, ctx, p):
        token, cells = sheet_range(ctx, p)
        data = feishu_request(
            ctx, "GET", f"/open-apis/sheets/v2/spreadsheets/{segment(token)}/values/{range_segment(cells)}",
            params={"valueRenderOption": "ToString", "dateTimeRenderOption": "FormattedString"},
        )
        values = (data.get("valueRange") or {}).get("values") or []
        lines = ["\t".join("" if v is None else str(v) for v in row) for row in values]
        yield from self.done(f"{cells} ({len(values)} row(s)):\n" + "\n".join(lines), {"range": cells, "values": values},
                             range=cells, values=values)
