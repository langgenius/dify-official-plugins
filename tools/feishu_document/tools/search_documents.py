from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage

from tools.feishu_api_utils import FeishuRequest, SignInAware, _strip_highlight

SEARCH_PATH = "/open-apis/search/v2/doc_wiki/search"
MAX_QUERY = 30  # The Open Platform rejects longer queries (99992402) instead of cutting them.
SORTS = {
    "default": "DEFAULT_TYPE",
    "edit_time": "EDIT_TIME",
    "edit_time_asc": "EDIT_TIME_ASC",
    "open_time": "OPEN_TIME",
    "create_time": "CREATE_TIME",
}


def _csv(value: Any) -> list[str]:
    return [v.strip() for v in str(value or "").replace("，", ",").replace("\n", ",").split(",") if v.strip()]


def build_search_body(p: dict[str, Any]) -> dict:
    """The Search v2 request: one call over cloud docs (doc_filter) and/or wiki pages (wiki_filter)."""
    query = str(p.get("query") or "").strip()
    if len(query) > MAX_QUERY:
        raise ValueError(
            f"The keyword is {len(query)} characters; Feishu accepts at most {MAX_QUERY}. "
            "Search with a few key words (names, project, topic), not the whole question."
        )
    folders, spaces = _csv(p.get("folder_tokens")), _csv(p.get("space_ids"))
    if folders and spaces:
        raise ValueError("Use folder_tokens (cloud docs) or space_ids (wiki), not both.")
    scope = str(p.get("scope") or "all").strip().lower()
    if scope not in ("all", "docs", "wiki"):
        raise ValueError("scope must be all, docs or wiki.")
    if folders:
        scope = "docs"
    elif spaces:
        scope = "wiki"
    sort = str(p.get("sort") or "default").strip().lower()
    if sort not in SORTS:
        raise ValueError(f"sort must be one of: {', '.join(SORTS)}.")
    types = [t.upper() for t in _csv(p.get("doc_types"))]
    if not query and not (types or folders or spaces):
        raise ValueError("Give a keyword, or at least one filter (doc_types, folder_tokens or space_ids).")

    shared: dict[str, Any] = {"doc_types": types} if types else {}
    if str(p.get("only_title")).lower() in ("true", "1"):
        shared["only_title"] = True
    if sort != "default":
        shared["sort_type"] = SORTS[sort]
    try:
        page_size = int(p.get("page_size") or 20)
    except (TypeError, ValueError):
        page_size = 20
    body: dict[str, Any] = {"query": query, "page_size": max(1, min(page_size, 20))}
    if str(p.get("page_token") or "").strip():
        body["page_token"] = str(p["page_token"]).strip()
    if scope in ("all", "docs"):
        body["doc_filter"] = {**shared, **({"folder_tokens": folders} if folders else {})}
    if scope in ("all", "wiki"):
        body["wiki_filter"] = {**shared, **({"space_ids": spaces} if spaces else {})}
    return body


def to_result(data: dict) -> dict:
    items = []
    for unit in data.get("res_units") or []:
        meta = unit.get("result_meta") or {}
        items.append(
            {
                "title": _strip_highlight(unit.get("title_highlighted", "")),
                "summary": _strip_highlight(unit.get("summary_highlighted", "")),
                "type": meta.get("doc_types") or unit.get("entity_type", ""),
                "token": meta.get("token", ""),
                "url": meta.get("url", ""),
                "owner": meta.get("owner_name", ""),
                "update_time": meta.get("update_time"),
            }
        )
    return {"items": items, "total": data.get("total"), "has_more": data.get("has_more", False), "page_token": data.get("page_token", "")}


class SearchDocumentsTool(SignInAware, Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        body = build_search_body(tool_parameters)
        client = FeishuRequest.for_tool(self)
        yield self.create_json_message(to_result(client._data(SEARCH_PATH, payload=body)))
