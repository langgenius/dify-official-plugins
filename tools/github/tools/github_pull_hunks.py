import json
import re
from collections.abc import Generator
from fnmatch import fnmatchcase
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin.errors.model import InvokeError

from .github_auth import resolve_access_token
from .github_error_handler import handle_github_api_error
from .github_session import retrying_session

# GitHub lists at most 3000 files of a pull request, 100 to a page.
MAX_PAGES = 30

HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", re.MULTILINE)


def pull_files(pull_url: str, headers: dict[str, str]) -> list[dict[str, Any]]:
    """Every changed file of a pull request, as GitHub describes it."""
    files: list[dict[str, Any]] = []
    with retrying_session() as session:
        for page in range(1, MAX_PAGES + 1):
            response = session.request(
                method="GET", headers=headers, url=f"{pull_url}/files", params={"per_page": 100, "page": page}
            )
            if response.status_code != 200:
                handle_github_api_error(response, "get the pull request's diff")
            files += response.json()
            if "next" not in response.links:
                break
    return files


def split_hunks(patch: str) -> list[dict[str, Any]]:
    """The hunks of a file's patch, each with the lines it spans in the new file."""
    # Only a header starts a line with "@@": a line of code has its "+", "-" or " " first.
    headers = list(HUNK.finditer(patch))
    ends = [h.start() - 1 for h in headers[1:]] + [len(patch)]
    hunks = []
    for header, end in zip(headers, ends):
        start, length = int(header[3]), int(header[4] or 1)
        hunks.append(
            {"patch": patch[header.start() : end], "start_line": start, "end_line": start + max(length, 1) - 1}
        )
    return hunks


def excluded(path: str, patterns: list[str]) -> bool:
    """Whether a pattern matches the path or, if it has no slash, one of the path's parts."""
    return any(
        fnmatchcase(path, pattern) if "/" in pattern else any(fnmatchcase(part, pattern) for part in path.split("/"))
        for pattern in patterns
    )


def adds_lines(patch: str) -> bool:
    return any(line.startswith("+") for line in patch.split("\n"))


class GithubPullHunksTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        """
        Get the changes of a pull request hunk by hunk. A failure fails the node.
        """
        owner = tool_parameters.get("owner", "")
        repo = tool_parameters.get("repo", "")
        pull_number = tool_parameters.get("pull_number")
        patterns = [p.strip() for p in (tool_parameters.get("exclude") or "").splitlines() if p.strip()]
        added_only = tool_parameters.get("added_only", False)

        for name, value in (("owner", owner), ("repo", repo), ("pull_number", pull_number)):
            if not value:
                raise InvokeError(f"Please input {name}")

        try:
            access_token = resolve_access_token(self.runtime.credentials)
            headers = {
                "Content-Type": "application/vnd.github+json",
                "Authorization": f"Bearer {access_token}",
                "X-GitHub-Api-Version": "2022-11-28",
            }
            files = pull_files(f"https://api.github.com/repos/{owner}/{repo}/pulls/{int(pull_number)}", headers)
        except InvokeError:
            raise
        except Exception as e:
            raise InvokeError(f"GitHub API request failed: {e}") from e

        files = [file for file in files if not excluded(file["filename"], patterns)]
        result = {
            "hunks": [
                {"path": file["filename"], "status": file.get("status", ""), **hunk}
                for file in files
                for hunk in split_hunks(file.get("patch") or "")
                if not added_only or adds_lines(hunk["patch"])
            ],
            "files_without_patch": [file["filename"] for file in files if not file.get("patch")],
        }
        yield self.create_text_message(json.dumps(result, ensure_ascii=False, indent=2))
        for name, value in result.items():
            yield self.create_variable_message(name, value)
