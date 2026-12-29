from typing import Any


def format_pages(pages: list[dict[str, Any]]) -> str:
    sections = []
    for index, page in enumerate(pages, 1):
        url = page.get("url")
        title = page.get("title") or url or "Untitled"
        link = f"[{title}]({url})" if url else title
        lines = [f"### {index}. {link}"]
        if page.get("publishedDate"):
            lines.append(page["publishedDate"])
        if page.get("summary"):
            lines.append(page["summary"])
        lines.extend(f"- {excerpt}" for excerpt in page.get("highlights") or [])
        if page.get("text"):
            lines.append(page["text"])
        if page.get("subpages"):
            lines.extend(["**Subpages**", format_pages(page["subpages"])])
        sections.append("\n\n".join(lines))
    return "\n\n".join(sections)


def format_results(data: dict[str, Any]) -> str:
    sections = [format_pages(data.get("results") or [])]
    for item in data.get("statuses") or []:
        if item["status"] == "error":
            reason = (item.get("error") or {}).get("tag", "Fetch failed")
            sections.append(f"**{reason}** — {item['id']}")
    return "\n\n".join(filter(None, sections)) or "No results found."
