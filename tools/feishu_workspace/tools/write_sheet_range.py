from dify_plugin import Tool
from tools.common import FeishuTool, json_param
from tools.feishu_client import FeishuError, feishu_request, segment
from tools.sheet_util import sheet_range


class WriteSheetRangeTool(FeishuTool, Tool):
    def run(self, ctx, p):
        token, cells = sheet_range(ctx, p)
        values = json_param(p.get("values"), "values", list)
        if not values or not all(isinstance(row, list) for row in values):
            raise FeishuError('values must be a JSON array of rows, e.g. [["Name", "Score"], ["Ada", 95]].')
        data = feishu_request(ctx, "PUT", f"/open-apis/sheets/v2/spreadsheets/{segment(token)}/values",
                              json_body={"valueRange": {"range": cells, "values": values}})
        updated = data.get("updatedCells") or sum(len(r) for r in values)
        yield from self.done(f"Wrote {updated} cell(s) to {data.get('updatedRange') or cells}.", None,
                             range=data.get("updatedRange") or cells, updated_cells=int(updated))
