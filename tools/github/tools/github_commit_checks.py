import json
import re
from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin.errors.model import InvokeError

from .github_auth import resolve_access_token
from .github_error_handler import handle_github_api_error
from .github_result import report, report_failure
from .github_session import retrying_session

# 1000 checks: no commit has more.
MAX_PAGES = 10

QUERY = """
query ($owner: String!, $repo: String!, $sha: GitObjectID!, $after: String) {
  repository(owner: $owner, name: $repo) {
    object(oid: $sha) {
      ... on Commit {
        statusCheckRollup {
          contexts(first: 100, after: $after) {
            pageInfo { hasNextPage endCursor }
            nodes {
              __typename
              ... on CheckRun { name status conclusion }
              ... on StatusContext { context state }
            }
          }
        }
      }
    }
  }
}
"""


def check_of(node: dict[str, Any]) -> dict[str, str]:
    """A check run or commit status as one of success, skipped, pending and failure. Neutral proves nothing either."""
    if node["__typename"] == "StatusContext":
        state = node["state"]
        return {
            "name": node["context"],
            "state": "success" if state == "SUCCESS" else "pending" if state in ("PENDING", "EXPECTED") else "failure",
        }
    if node["status"] != "COMPLETED":
        return {"name": node["name"], "state": "pending"}
    conclusion = node["conclusion"]
    state = "success" if conclusion == "SUCCESS" else "skipped" if conclusion in ("SKIPPED", "NEUTRAL") else "failure"
    return {"name": node["name"], "state": state}


def names(checks: list[dict[str, str]]) -> str:
    seen = list(dict.fromkeys(f"`{c['name']}`" for c in checks))
    return ", ".join(seen[:5]) + (f" (+{len(seen) - 5} more)" if len(seen) > 5 else "")


def pattern(p: str) -> re.Pattern[str]:
    return re.compile("^" + ".*".join(re.escape(part) for part in p.split("*")) + "$")


def ci_state(checks: list[dict[str, str]], required: list[str]) -> tuple[str, str]:
    """
    Passed when nothing failed, nothing is still going, and for every pattern in `required`
    some check ran and all that match succeeded: skipped is not passed.
    """
    failed = [c for c in checks if c["state"] == "failure"]
    if failed:
        return "failed", f"failed: {names(failed)}"
    pending = [c for c in checks if c["state"] == "pending"]
    if pending:
        return "pending", f"still running: {names(pending)}"
    owed = []
    for p in required:
        ran = [c for c in checks if pattern(p).match(c["name"])]
        if not ran or any(c["state"] != "success" for c in ran):
            owed.append(f"`{p}`")
    if owed:
        return "pending", f"did not run: {', '.join(owed)}"
    return "passed", ""


class GithubCommitChecksTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        """
        Get the CI checks of a commit, and whether they passed
        """
        owner = tool_parameters.get("owner", "")
        repo = tool_parameters.get("repo", "")
        sha = str(tool_parameters.get("sha") or "").strip()
        required = [w for w in re.split(r"[\n,]+", str(tool_parameters.get("required") or "")) if w.strip()]
        required = [w.strip() for w in required]
        empty = {"checks": [], "state": "", "detail": ""}

        for name, value in (("owner", owner), ("repo", repo), ("sha", sha)):
            if not value:
                yield from report_failure(self, tool_parameters, f"Please input {name}", **empty)
                return

        try:
            checks: list[dict[str, str]] = []
            after = None
            with retrying_session() as session:
                for _ in range(MAX_PAGES):
                    response = session.request(
                        method="POST",
                        headers={"Authorization": f"Bearer {resolve_access_token(self.runtime.credentials)}"},
                        url="https://api.github.com/graphql",
                        json={
                            "query": QUERY,
                            "variables": {
                                "owner": owner,
                                "repo": repo,
                                "sha": sha,
                                "after": after,
                            },
                        },
                    )
                    if response.status_code != 200:
                        handle_github_api_error(response, f"get the checks of {owner}/{repo}@{sha}")
                    answer = response.json()
                    # GraphQL answers 200 when it refuses, too.
                    if answer.get("errors"):
                        raise InvokeError("; ".join(e.get("message", str(e)) for e in answer["errors"]))
                    found = ((answer["data"]["repository"] or {}).get("object") or {}).get("statusCheckRollup")
                    if not found:
                        break
                    contexts = found["contexts"]
                    checks += [check_of(node) for node in contexts["nodes"] if node]
                    if not contexts["pageInfo"]["hasNextPage"]:
                        break
                    after = contexts["pageInfo"]["endCursor"]
                else:
                    raise InvokeError(f"{owner}/{repo}@{sha} has more than {MAX_PAGES * 100} checks")
            state, detail = ci_state(checks, required)
            text = json.dumps(
                {"state": state, "detail": detail, "checks": checks},
                ensure_ascii=False,
                indent=2,
            )
            yield from report(self, text, checks=checks, state=state, detail=detail)
        except InvokeError as e:
            yield from report_failure(self, tool_parameters, f"❌ {e}", **empty)
        except Exception as e:
            yield from report_failure(self, tool_parameters, f"❌ GitHub API request failed: {e}", **empty)
