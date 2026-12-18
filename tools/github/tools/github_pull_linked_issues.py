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

# GitHub lists at most 100 to a page; a pull request rarely closes more than a few.
MAX_ISSUES = 100

# REST does not tell which issues a pull request closes.
QUERY = """
query ($owner: String!, $repo: String!, $number: Int!, $limit: Int!) {
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $number) {
      closingIssuesReferences(first: $limit) {
        nodes { number title body state url author { login } }
      }
    }
  }
}
"""


class GithubPullLinkedIssuesTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        """
        Get the issues that merging a pull request closes
        """
        owner = tool_parameters.get("owner", "")
        repo = tool_parameters.get("repo", "")
        pull_number = tool_parameters.get("pull_number")
        limit = min(max(int(tool_parameters.get("limit") or 10), 1), MAX_ISSUES)

        for name, value in (("owner", owner), ("repo", repo), ("pull_number", pull_number)):
            if not value:
                yield from report_failure(self, tool_parameters, f"Please input {name}", issues=[])
                return

        try:
            access_token = resolve_access_token(self.runtime.credentials)
            with retrying_session() as session:
                response = session.request(
                    method="POST",
                    headers={"Authorization": f"Bearer {access_token}"},
                    url="https://api.github.com/graphql",
                    json={
                        "query": QUERY,
                        "variables": {"owner": owner, "repo": repo, "number": int(pull_number), "limit": limit},
                    },
                )
            if response.status_code != 200:
                handle_github_api_error(response, f"get the issues linked to {owner}/{repo}#{pull_number}")
            answer = response.json()
            # GraphQL answers 200 when it refuses, too.
            if answer.get("errors"):
                raise InvokeError("; ".join(e.get("message", str(e)) for e in answer["errors"]))
            # An issue in a repository the token cannot read is null.
            nodes = answer["data"]["repository"]["pullRequest"]["closingIssuesReferences"]["nodes"]
            # The author is null for an account that is gone.
            issues = [node | {"author": (node["author"] or {}).get("login") or ""} for node in nodes if node]
            yield from report(self, json.dumps(issues, ensure_ascii=False, indent=2), issues=issues)
        except InvokeError as e:
            yield from report_failure(self, tool_parameters, f"❌ {e}", issues=[])
        except Exception as e:
            yield from report_failure(self, tool_parameters, f"❌ GitHub API request failed: {e}", issues=[])
