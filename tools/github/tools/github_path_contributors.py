import json
from collections import Counter
from collections.abc import Generator, Iterable
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin.errors.model import InvokeError

from .github_auth import resolve_access_token
from .github_error_handler import handle_github_api_error
from .github_result import report, report_failure
from .github_session import retrying_session

MAX_COMMITS = 50
MAX_PATHS = 20
# GitHub takes about a second to read a path's history and gives up on a query after ten.
PATHS_PER_QUERY = 5

# An expression names a branch or tag as well as a commit.
QUERY = """
query ($owner: String!, $repo: String!, $ref: String!, $limit: Int!, %s) {
  repository(owner: $owner, name: $repo) {
    object(expression: $ref) { ... on Commit { %s } }
  }
}
fragment People on CommitHistoryConnection {
  nodes {
    oid
    author { user { login } }
    associatedPullRequests(first: 1) { nodes { reviews(first: 20) { nodes { author { login } } } } }
  }
}
"""


def build_query(paths: list[str]) -> str:
    variables = ", ".join(f"$p{i}: String!" for i in range(len(paths)))
    fields = " ".join(f"p{i}: history(first: $limit, path: $p{i}) {{ ...People }}" for i in range(len(paths)))
    return QUERY % (variables, fields)


def count_people(commits: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Who wrote or reviewed each commit, most commits first. Accounts that are gone are null."""
    wrote, reviewed, either = Counter(), Counter(), Counter()
    for commit in commits:
        author = ((commit.get("author") or {}).get("user") or {}).get("login")
        authors = {author} if author else set()
        pulls = (commit.get("associatedPullRequests") or {}).get("nodes") or []
        reviews = [review for pull in pulls if pull for review in (pull.get("reviews") or {}).get("nodes") or []]
        # An author's reply to a review is a review of their own to GitHub.
        reviewers = {review["author"]["login"] for review in reviews if review and review.get("author")} - authors
        wrote.update(authors)
        reviewed.update(reviewers)
        either.update(authors | reviewers)
    return [
        {"login": login, "commits": n, "wrote": wrote[login], "reviewed": reviewed[login]}
        for login, n in sorted(either.items(), key=lambda item: (-item[1], item[0].lower()))
    ]


class GithubPathContributorsTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        """
        Get who recently wrote or reviewed the code at some paths
        """
        owner = tool_parameters.get("owner", "")
        repo = tool_parameters.get("repo", "")
        ref = tool_parameters.get("ref") or "HEAD"
        limit = min(max(int(tool_parameters.get("limit") or 10), 1), MAX_COMMITS)
        lines = (line.strip() for line in (tool_parameters.get("paths") or "").splitlines())
        paths = list(dict.fromkeys(line for line in lines if line))

        problem = next((f"Please input {name}" for name, value in (("owner", owner), ("repo", repo)) if not value), "")
        if len(paths) > MAX_PATHS:
            problem = f"Too many paths: {len(paths)}, at most {MAX_PATHS}"
        if problem:
            yield from report_failure(self, tool_parameters, problem, people=[])
            return

        try:
            commits: dict[str, dict[str, Any]] = {}
            if paths:
                access_token = resolve_access_token(self.runtime.credentials)
                with retrying_session() as session:
                    for start in range(0, len(paths), PATHS_PER_QUERY):
                        batch = paths[start : start + PATHS_PER_QUERY]
                        variables = {"owner": owner, "repo": repo, "ref": ref, "limit": limit}
                        variables |= {f"p{i}": path for i, path in enumerate(batch)}
                        response = session.request(
                            method="POST",
                            headers={"Authorization": f"Bearer {access_token}"},
                            url="https://api.github.com/graphql",
                            json={"query": build_query(batch), "variables": variables},
                        )
                        if response.status_code != 200:
                            handle_github_api_error(response, f"get the history of {owner}/{repo}")
                        answer = response.json()
                        # GraphQL answers 200 when it refuses, too.
                        if answer.get("errors"):
                            raise InvokeError("; ".join(e.get("message", str(e)) for e in answer["errors"]))
                        # Null when the ref is unknown, empty when it is not a commit.
                        histories = answer["data"]["repository"]["object"]
                        if not histories:
                            raise InvokeError(f"{ref} is not a commit, branch or tag of {owner}/{repo}")
                        # One commit can be in the history of several paths: it counts once.
                        commits |= {c["oid"]: c for history in histories.values() for c in history["nodes"]}
            people = count_people(commits.values())
            yield from report(self, json.dumps(people, ensure_ascii=False, indent=2), people=people)
        except InvokeError as e:
            yield from report_failure(self, tool_parameters, f"❌ {e}", people=[])
        except Exception as e:
            yield from report_failure(self, tool_parameters, f"❌ GitHub API request failed: {e}", people=[])
