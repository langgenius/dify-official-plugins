import json
from collections.abc import Generator
from datetime import datetime
from typing import Any

import requests
from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin.errors.model import InvokeError

from .github_auth import is_github_app, resolve_access_token
from .github_error_handler import handle_github_api_error
from .github_result import report
from .github_session import retrying_session


class GithubIssueCommentTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        """
        Create a comment on an issue
        """
        owner = tool_parameters.get("owner", "")
        repo = tool_parameters.get("repo", "")
        issue_number = tool_parameters.get("issue_number")
        body = tool_parameters.get("body", "")
        marker = str(tool_parameters.get("marker") or "")

        if not owner:
            yield self.create_text_message("Please input owner")
            return
        if not repo:
            yield self.create_text_message("Please input repo")
            return
        if not issue_number:
            yield self.create_text_message("Please input issue_number")
            return
        if not body:
            yield self.create_text_message("Please input comment body")
            return

        try:
            access_token = resolve_access_token(self.runtime.credentials)
            headers = {
                "Content-Type": "application/vnd.github+json",
                "Authorization": f"Bearer {access_token}",
                "X-GitHub-Api-Version": "2022-11-28",
            }
            api_domain = "https://api.github.com"
            url = f"{api_domain}/repos/{owner}/{repo}/issues/{int(issue_number)}/comments"
            if marker and marker not in body:
                raise InvokeError("The body must contain the marker, or the comment cannot be found again")
            own = self._own_comment(headers, url, marker, owner, repo, issue_number) if marker else None
            if own is not None and own.get("body") == body:
                yield from report(
                    self,
                    json.dumps(self._result(own), ensure_ascii=False, indent=2),
                    url=own.get("html_url", ""),
                )
                return

            s = requests.session()
            payload = {"body": body}
            if own is None:
                response = s.request(method="POST", headers=headers, url=url, json=payload)
            else:
                response = s.request(
                    method="PATCH",
                    headers=headers,
                    url=f"{api_domain}/repos/{owner}/{repo}/issues/comments/{own['id']}",
                    json=payload,
                )

            # API can return 200 or 201 for success
            if response.status_code in [200, 201]:
                comment = response.json()

                result = self._result(comment)
                s.close()
                yield from report(
                    self,
                    json.dumps(result, ensure_ascii=False, indent=2),
                    url=result["url"],
                )
            else:
                s.close()
                handle_github_api_error(response, f"create comment on issue {owner}/{repo}#{issue_number}")
        except InvokeError as e:
            yield from report(self, f"❌ {e}", f"❌ {e}", url="")
        except Exception as e:
            yield from report(
                self,
                f"❌ GitHub API request failed: {e}",
                f"❌ GitHub API request failed: {e}",
                url="",
            )

    @staticmethod
    def _result(comment: dict[str, Any]) -> dict[str, Any]:
        user_data = comment.get("user", {})
        user_login = user_data.get("login", "") if isinstance(user_data, dict) else ""
        stamp = lambda name: (
            datetime.strptime(comment[name], "%Y-%m-%dT%H:%M:%SZ").strftime("%Y-%m-%d %H:%M:%S")
            if comment.get(name)
            else ""
        )
        return {
            "success": True,
            "id": comment.get("id"),
            "user": user_login,
            "body": comment.get("body", ""),
            "created_at": stamp("created_at"),
            "updated_at": stamp("updated_at"),
            "url": comment.get("html_url", ""),
        }

    def _own_comment(
        self,
        headers: dict[str, str],
        url: str,
        marker: str,
        owner: str,
        repo: str,
        issue_number: Any,
    ) -> dict[str, Any] | None:
        """
        The first comment with the marker that these credentials wrote. Anyone can write the
        marker: a GitHub App's comments are its bot's, a token's are its user's.
        """
        with retrying_session() as session:
            if is_github_app(self.runtime.credentials):
                mine = lambda user: user.get("type") == "Bot"
            else:
                me = session.request(method="GET", headers=headers, url="https://api.github.com/user")
                if me.status_code != 200:
                    handle_github_api_error(me, "find out whose token this is")
                login = me.json()["login"].lower()
                mine = lambda user: (user.get("login") or "").lower() == login
            page = 1
            while page:
                response = session.request(
                    method="GET",
                    headers=headers,
                    url=url,
                    params={"per_page": 100, "page": page},
                )
                if response.status_code != 200:
                    handle_github_api_error(response, f"get comments on issue {owner}/{repo}#{issue_number}")
                for comment in response.json():
                    if marker in (comment.get("body") or "") and mine(comment.get("user") or {}):
                        return comment
                page = page + 1 if "next" in response.links else 0
        return None
