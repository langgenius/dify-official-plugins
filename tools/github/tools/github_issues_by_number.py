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

MAX_NUMBERS = 50

QUERY = """
query ($owner: String!, $repo: String!, %s) {
  repository(owner: $owner, name: $repo) { %s }
}
fragment Found on Issue { number title state url author { login } }
"""


def build_query(count: int) -> str:
    variables = ", ".join(f"$n{i}: Int!" for i in range(count))
    fields = " ".join(f"i{i}: issueOrPullRequest(number: $n{i}) {{ ...Found }}" for i in range(count))
    return QUERY % (variables, fields)


class GithubIssuesByNumberTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        """
        Get issues by their numbers
        """
        owner = tool_parameters.get("owner", "")
        repo = tool_parameters.get("repo", "")
        try:
            for name, value in (("owner", owner), ("repo", repo)):
                if not value:
                    raise ValueError(f"Please input {name}")
            words = str(tool_parameters.get("numbers") or "").replace(",", " ").split()
            try:
                numbers = list(dict.fromkeys(int(word.lstrip("#")) for word in words))
            except ValueError:
                raise ValueError("Numbers must be whole numbers, one per line") from None
            if len(numbers) > MAX_NUMBERS:
                raise ValueError(f"Too many numbers: {len(numbers)}, at most {MAX_NUMBERS}")
        except ValueError as e:
            yield from report_failure(self, tool_parameters, str(e), issues=[])
            return

        try:
            issues = []
            if numbers:
                with retrying_session() as session:
                    response = session.request(
                        method="POST",
                        headers={"Authorization": f"Bearer {resolve_access_token(self.runtime.credentials)}"},
                        url="https://api.github.com/graphql",
                        json={
                            "query": build_query(len(numbers)),
                            "variables": {"owner": owner, "repo": repo}
                            | {f"n{i}": number for i, number in enumerate(numbers)},
                        },
                    )
                if response.status_code != 200:
                    handle_github_api_error(response, f"get issues of {owner}/{repo}")
                answer = response.json()
                found = (answer.get("data") or {}).get("repository")
                # A number that does not exist is an error next to what the others came to.
                if found is None:
                    errors = answer.get("errors") or [{"message": "no answer"}]
                    raise InvokeError("; ".join(e.get("message", str(e)) for e in errors))
                # A pull request matches no fields of the fragment.
                issues = [
                    node | {"author": (node["author"] or {}).get("login") or ""}
                    for node in found.values()
                    if node and "number" in node
                ]
            yield from report(self, json.dumps(issues, ensure_ascii=False, indent=2), issues=issues)
        except InvokeError as e:
            yield from report_failure(self, tool_parameters, f"❌ {e}", issues=[])
        except Exception as e:
            yield from report_failure(self, tool_parameters, f"❌ GitHub API request failed: {e}", issues=[])
