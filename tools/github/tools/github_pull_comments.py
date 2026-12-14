import json
from collections.abc import Generator
from datetime import datetime
from typing import Any

import requests
from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin.errors.model import InvokeError

from .github_auth import resolve_access_token
from .github_error_handler import handle_github_api_error
from .github_result import report, report_failure
from .github_session import retrying_session


class GithubPullCommentsTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        """
        Get comments on a pull request
        """
        owner = tool_parameters.get("owner", "")
        repo = tool_parameters.get("repo", "")
        pull_number = tool_parameters.get("pull_number")
        comment_type = tool_parameters.get("comment_type", "all")
        per_page = tool_parameters.get("per_page", 30)
        all_pages = tool_parameters.get("all_pages", False)
        if all_pages:
            per_page = 100

        if not owner:
            yield from report_failure(self, tool_parameters, "Please input owner", issue_comments=[], review_comments=[])
            return
        if not repo:
            yield from report_failure(self, tool_parameters, "Please input repo", issue_comments=[], review_comments=[])
            return
        if not pull_number:
            yield from report_failure(self, tool_parameters, "Please input pull_number", issue_comments=[], review_comments=[])
            return

        try:
            access_token = resolve_access_token(self.runtime.credentials)
            headers = {
                "Content-Type": "application/vnd.github+json",
                "Authorization": f"Bearer {access_token}",
                "X-GitHub-Api-Version": "2022-11-28",
            }
            api_domain = "https://api.github.com"
            s = retrying_session()
            result = {"issue_comments": [], "review_comments": []}

            def get_comments(url: str) -> tuple[requests.Response, list[dict[str, Any]]]:
                """One page, or every page. The response is the last one: a page that fails ends it."""
                found: list[dict[str, Any]] = []
                params = {"per_page": per_page}
                response = s.request(method="GET", headers=headers, url=url, params=params)
                while response.status_code == 200:
                    found += response.json()
                    if not all_pages or "next" not in response.links:
                        break
                    params = {**params, "page": params.get("page", 1) + 1}
                    response = s.request(method="GET", headers=headers, url=url, params=params)
                return response, found

            # Get issue comments (general comments on the PR)
            if comment_type in ["all", "issue"]:
                issue_url = f"{api_domain}/repos/{owner}/{repo}/issues/{int(pull_number)}/comments"
                response, comments = get_comments(issue_url)

                if response.status_code == 200:
                    for comment in comments:
                        result["issue_comments"].append({
                            "id": comment.get("id"),
                            "user": comment.get("user", {}).get("login", ""),
                            "body": comment.get("body", ""),
                            "created_at": datetime.strptime(
                                comment.get("created_at", ""), "%Y-%m-%dT%H:%M:%SZ"
                            ).strftime("%Y-%m-%d %H:%M:%S") if comment.get("created_at") else "",
                            "updated_at": datetime.strptime(
                                comment.get("updated_at", ""), "%Y-%m-%dT%H:%M:%SZ"
                            ).strftime("%Y-%m-%d %H:%M:%S") if comment.get("updated_at") else "",
                            "url": comment.get("html_url", ""),
                        })
                else:
                    handle_github_api_error(response, f"get issue comments for pull request {owner}/{repo}#{pull_number}")

            # Get review comments (comments on specific lines of code)
            if comment_type in ["all", "review"]:
                review_url = f"{api_domain}/repos/{owner}/{repo}/pulls/{int(pull_number)}/comments"
                response, comments = get_comments(review_url)

                if response.status_code == 200:
                    for comment in comments:
                        result["review_comments"].append({
                            "id": comment.get("id"),
                            "user": comment.get("user", {}).get("login", ""),
                            "body": comment.get("body", ""),
                            "path": comment.get("path", ""),
                            "line": comment.get("line"),
                            "original_line": comment.get("original_line"),
                            "side": comment.get("side", ""),
                            "commit_id": comment.get("commit_id", "")[:7] if comment.get("commit_id") else "",
                            "in_reply_to_id": comment.get("in_reply_to_id"),
                            "created_at": datetime.strptime(
                                comment.get("created_at", ""), "%Y-%m-%dT%H:%M:%SZ"
                            ).strftime("%Y-%m-%d %H:%M:%S") if comment.get("created_at") else "",
                            "updated_at": datetime.strptime(
                                comment.get("updated_at", ""), "%Y-%m-%dT%H:%M:%SZ"
                            ).strftime("%Y-%m-%d %H:%M:%S") if comment.get("updated_at") else "",
                            "url": comment.get("html_url", ""),
                        })
                else:
                    handle_github_api_error(response, f"get review comments for pull request {owner}/{repo}#{pull_number}")

            s.close()

            # Add summary counts
            result["total_issue_comments"] = len(result["issue_comments"])
            result["total_review_comments"] = len(result["review_comments"])

            yield from report(
                self,
                json.dumps(result, ensure_ascii=False, indent=2),
                issue_comments=result["issue_comments"],
                review_comments=result["review_comments"],
            )

        except InvokeError as e:
            yield from report_failure(self, tool_parameters, f"❌ {str(e)}", issue_comments=[], review_comments=[])
        except Exception as e:
            yield from report_failure(self, tool_parameters, f"❌ GitHub API request failed: {e}", issue_comments=[], review_comments=[])
