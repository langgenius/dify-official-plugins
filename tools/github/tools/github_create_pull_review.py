import json
import re
from collections.abc import Generator
from datetime import datetime
from typing import Any

import requests

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin.errors.model import InvokeError

from .github_auth import resolve_access_token
from .github_error_handler import handle_github_api_error
from .github_session import retrying_session


_COMMENT_FIELDS = ("path", "body", "line", "side", "start_line", "start_side")
_SIDES = ("LEFT", "RIGHT")


def parse_review_comments(value: Any) -> list[dict[str, Any]]:
    """
    Parse the inline comments of a review: a list, or the same list as JSON.

    Dify wraps text it cannot read as an array in a list of one, so an empty field
    arrives as [""]. Unwrap it to report the text itself.

    Raises:
        InvokeError: If a comment is not one GitHub could place, naming which and why
    """
    if isinstance(value, list) and len(value) == 1 and (value[0] is None or isinstance(value[0], str)):
        value = value[0]
    if value is None or value == "":
        return []
    if isinstance(value, str):
        if not value.strip():
            return []
        try:
            value = json.loads(value)
        except ValueError as e:
            raise InvokeError(f"comments is not valid JSON: {e}") from e
    if not isinstance(value, list):
        raise InvokeError("comments must be a JSON array of objects.")
    return [_parse_comment(i, comment) for i, comment in enumerate(value)]


def _parse_comment(index: int, comment: Any) -> dict[str, Any]:
    at = f"comments[{index}]"
    if not isinstance(comment, dict):
        raise InvokeError(f"{at} must be an object.")
    unknown = sorted(set(comment) - set(_COMMENT_FIELDS))
    if unknown:
        raise InvokeError(f"{at} has unknown fields: {', '.join(unknown)}. Allowed: {', '.join(_COMMENT_FIELDS)}.")
    out = {name: value for name, value in comment.items() if value is not None}
    for name in ("path", "body"):
        if not isinstance(out.get(name), str) or not out[name].strip():
            raise InvokeError(f"{at}.{name} is required and must be text.")
    if "line" not in out:
        raise InvokeError(f"{at}.line is required.")
    for name in ("line", "start_line"):
        if name in out and (type(out[name]) is not int or out[name] < 1):
            raise InvokeError(f"{at}.{name} must be a positive whole number.")
    for name in ("side", "start_side"):
        if name in out and out[name] not in _SIDES:
            raise InvokeError(f"{at}.{name} must be LEFT or RIGHT.")
    out.setdefault("side", "RIGHT")
    if "start_line" in out:
        out.setdefault("start_side", out["side"])
    return out


_HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def diff_lines(patch: str) -> dict[tuple[str, int], int]:
    """The lines of a file's patch that GitHub takes a comment on, by side and number, with the hunk each is in."""
    lines: dict[tuple[str, int], int] = {}
    hunk = left = right = 0
    for text in patch.split("\n"):
        if match := _HUNK.match(text):
            hunk += 1
            left, right = int(match[1]), int(match[2])
        elif text.startswith("+"):
            lines["RIGHT", right] = hunk
            right += 1
        elif text.startswith("-"):
            lines["LEFT", left] = hunk
            left += 1
        elif text.startswith(" "):
            lines["LEFT", left] = lines["RIGHT", right] = hunk
            left += 1
            right += 1
    return lines


def _in_diff(comment: dict[str, Any], lines: dict[tuple[str, int], int]) -> bool:
    hunk = lines.get((comment["side"], comment["line"]))
    if hunk is None or "start_line" not in comment:
        return hunk is not None
    return lines.get((comment["start_side"], comment["start_line"])) == hunk


def _as_text(comment: dict[str, Any]) -> str:
    start = f"{comment['start_line']}-" if "start_line" in comment else ""
    body = comment["body"].strip().replace("\n", "\n  ")
    return f"- `{comment['path']}:{start}{comment['line']}`\n\n  {body}"


def pull_patches(pull_url: str, headers: dict[str, str]) -> dict[str, str]:
    """The patch of every file of a pull request that has one."""
    patches: dict[str, str] = {}
    with retrying_session() as session:
        # GitHub lists at most 3000 files, 100 to a page.
        for page in range(1, 31):
            response = session.request(
                method="GET", headers=headers, url=f"{pull_url}/files", params={"per_page": 100, "page": page}
            )
            if response.status_code != 200:
                handle_github_api_error(response, "get the pull request's diff")
            patches.update({f["filename"]: f["patch"] for f in response.json() if f.get("patch")})
            if "next" not in response.links:
                break
    return patches


class GithubCreatePullReviewTool(Tool):
    def _report(self, text: str, url: str = "", error: str = "") -> Generator[ToolInvokeMessage, None, None]:
        """The result as text, and as variables a workflow can branch on."""
        yield self.create_text_message(text)
        yield self.create_variable_message("success", not error)
        yield self.create_variable_message("url", url)
        yield self.create_variable_message("error", error)

    def _fail(self, error: str) -> Generator[ToolInvokeMessage, None, None]:
        yield from self._report(error, error=error)

    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        """
        Create a review on a pull request
        """
        owner = tool_parameters.get("owner", "")
        repo = tool_parameters.get("repo", "")
        pull_number = tool_parameters.get("pull_number")
        event = tool_parameters.get("event", "").upper()
        body = tool_parameters.get("body", "")
        commit_id = tool_parameters.get("commit_id", "")

        if not owner:
            yield from self._fail("Please input owner")
            return
        if not repo:
            yield from self._fail("Please input repo")
            return
        if not pull_number:
            yield from self._fail("Please input pull_number")
            return
        if not event:
            yield from self._fail("Please input event (APPROVE, REQUEST_CHANGES, or COMMENT)")
            return

        # Validate event
        valid_events = ["APPROVE", "REQUEST_CHANGES", "COMMENT"]
        if event not in valid_events:
            yield from self._fail(f"Invalid event. Must be one of: {', '.join(valid_events)}")
            return

        # Body is required for REQUEST_CHANGES and COMMENT
        if event in ["REQUEST_CHANGES", "COMMENT"] and not body:
            yield from self._fail(f"Body is required when event is {event}")
            return

        try:
            comments = parse_review_comments(tool_parameters.get("comments"))
            access_token = resolve_access_token(self.runtime.credentials)
            headers = {
                "Content-Type": "application/vnd.github+json",
                "Authorization": f"Bearer {access_token}",
                "X-GitHub-Api-Version": "2022-11-28",
            }
            s = requests.session()
            api_domain = "https://api.github.com"
            pull_url = f"{api_domain}/repos/{owner}/{repo}/pulls/{int(pull_number)}"
            url = f"{pull_url}/reviews"

            if comments and tool_parameters.get("move_outside_diff"):
                lines = {path: diff_lines(patch) for path, patch in pull_patches(pull_url, headers).items()}
                outside = [c for c in comments if not _in_diff(c, lines.get(c["path"], {}))]
                comments = [c for c in comments if c not in outside]
                body = "\n\n".join(filter(None, [body, *map(_as_text, outside)]))

            payload: dict[str, Any] = {"event": event}
            if body:
                payload["body"] = body
            if commit_id:
                payload["commit_id"] = commit_id
            if comments:
                payload["comments"] = comments

            response = s.request(method="POST", headers=headers, url=url, json=payload)

            # API can return 200 or 201 for success
            if response.status_code in [200, 201]:
                review = response.json()

                # Safely extract user login
                user_data = review.get("user", {})
                user_login = user_data.get("login", "") if isinstance(user_data, dict) else ""

                result = {
                    "success": True,
                    "id": review.get("id"),
                    "user": user_login,
                    "state": review.get("state", ""),
                    "body": review.get("body", "") or "",
                    "commit_id": review.get("commit_id", "")[:7] if review.get("commit_id") else "",
                    "submitted_at": datetime.strptime(review.get("submitted_at", ""), "%Y-%m-%dT%H:%M:%SZ").strftime(
                        "%Y-%m-%d %H:%M:%S"
                    )
                    if review.get("submitted_at")
                    else "",
                    "url": review.get("html_url", ""),
                    "inline_comments": len(comments),
                }

                s.close()
                yield from self._report(json.dumps(result, ensure_ascii=False, indent=2), url=result["url"])
            else:
                s.close()
                handle_github_api_error(response, f"create review for pull request {owner}/{repo}#{pull_number}")
        except InvokeError as e:
            yield from self._fail(f"❌ {str(e)}")
        except Exception as e:
            yield from self._fail(f"❌ GitHub API request failed: {e}")
