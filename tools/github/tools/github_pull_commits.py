import json
from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin.errors.model import InvokeError

from .github_auth import resolve_access_token
from .github_error_handler import handle_github_api_error
from .github_result import report, report_failure
from .github_session import retrying_session


class GithubPullCommitsTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        """
        Get the commits of a pull request, oldest first
        """
        for name in ("owner", "repo", "pull_number"):
            if not tool_parameters.get(name):
                yield from report_failure(self, tool_parameters, f"Please input {name}", commits=[])
                return
        where = f"{tool_parameters['owner']}/{tool_parameters['repo']}"
        number = int(tool_parameters["pull_number"])

        try:
            headers = {
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {resolve_access_token(self.runtime.credentials)}",
                "X-GitHub-Api-Version": "2022-11-28",
            }
            url = f"https://api.github.com/repos/{where}/pulls/{number}/commits"
            commits = []
            with retrying_session() as session:
                page = 1
                while page:
                    response = session.request(
                        method="GET", headers=headers, url=url, params={"per_page": 100, "page": page}
                    )
                    if response.status_code != 200:
                        handle_github_api_error(response, f"get commits for pull request {where}#{number}")
                    commits += [
                        {
                            "sha": item["sha"],
                            "message": item["commit"]["message"],
                            # Null when GitHub does not know whose commit it is.
                            "author": (item.get("author") or {}).get("login") or "",
                            "date": item["commit"]["committer"]["date"],
                            "parents": len(item["parents"]),
                        }
                        for item in response.json()
                    ]
                    page = page + 1 if "next" in response.links else 0
            yield from report(self, json.dumps(commits, ensure_ascii=False, indent=2), commits=commits)
        except InvokeError as e:
            yield from report_failure(self, tool_parameters, f"❌ {e}", commits=[])
        except Exception as e:
            yield from report_failure(self, tool_parameters, f"❌ GitHub API request failed: {e}", commits=[])
