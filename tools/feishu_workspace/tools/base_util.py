from tools.common import doc_token, url_query
from tools.feishu_client import FeishuError, segment


def table_path(p) -> tuple[str, str]:
    """'/open-apis/bitable/v1/apps/<app>/tables/<table>' from a Base URL or app_token + table_id."""
    base = str(p.get("base") or "").strip()
    if not base:
        raise FeishuError("base is required: a Base URL or its app_token.")
    app_token, _ = doc_token(base, ("base",))
    table_id = str(p.get("table_id") or "").strip() or url_query(base, "table") or ""
    if not table_id:
        raise FeishuError("table_id is required (or pass a Base URL that contains ?table=...).")
    return f"/open-apis/bitable/v1/apps/{segment(app_token)}/tables/{segment(table_id)}", url_query(base, "view") or ""
