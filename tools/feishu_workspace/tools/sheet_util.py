from urllib.parse import quote

from tools.common import doc_token, url_query
from tools.feishu_client import FeishuError, feishu_request, segment


def sheet_range(ctx, p) -> tuple[str, str]:
    """(spreadsheet token, 'sheetId!A1:C10'); a range without a sheet uses ?sheet= from the URL or the first sheet."""
    spreadsheet = str(p.get("spreadsheet") or "").strip()
    if not spreadsheet:
        raise FeishuError("spreadsheet is required: a spreadsheet URL or its token.")
    token, _ = doc_token(spreadsheet, ("sheets",))
    cells = str(p.get("range") or "").strip()
    if not cells:
        raise FeishuError("range is required, e.g. A1:C10 or <sheetId>!A1:C10.")
    if "!" not in cells:
        sheet_id = url_query(spreadsheet, "sheet")
        if not sheet_id:
            sheets = feishu_request(ctx, "GET", f"/open-apis/sheets/v3/spreadsheets/{segment(token)}/sheets/query").get("sheets") or []
            if not sheets:
                raise FeishuError("The spreadsheet has no sheets.")
            sheet_id = sheets[0].get("sheet_id", "")
        cells = f"{sheet_id}!{cells}"
    return token, cells


def range_segment(cells: str) -> str:
    # '!' and ':' are part of Feishu's range syntax; '/' (and everything else) is encoded.
    return quote(cells, safe="!:")
