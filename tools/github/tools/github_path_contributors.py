import json
import re
from collections import defaultdict
from collections.abc import Generator, Iterable
from datetime import datetime, timezone
from math import sqrt
from typing import Any

import requests
from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin.errors.model import InvokeError

from .github_auth import resolve_access_token
from .github_error_handler import handle_github_api_error
from .github_result import report, report_failure
from .github_session import retrying_session

MAX_COMMITS = 50
MAX_PATHS = 20
# GitHub takes longer for each path and gives up on a query after ten seconds.
PATHS_PER_QUERY = 5
SIZES_TIMEOUT = 10
HALF_LIFE_DAYS = 182

# An expression names a branch or tag as well as a commit.
QUERY = """
query ($owner: String!, $repo: String!, $ref: String!, $limit: Int!, %s) {
  repository(owner: $owner, name: $repo) {
    object(expression: $ref) { ... on Commit { %s } }
  }
}
fragment Commits on CommitHistoryConnection {
  nodes { oid message committedDate %s author { user { login } } }
}
"""


def build_query(paths: list[str], sizes: bool) -> str:
    variables = ", ".join(f"$p{i}: String!" for i in range(len(paths)))
    fields = " ".join(f"p{i}: history(first: $limit, path: $p{i}) {{ ...Commits }}" for i in range(len(paths)))
    return QUERY % (variables, fields, "changedFilesIfAvailable" if sizes else "")


def parse_paths(paths: str, weights: str) -> dict[str, float]:
    """Each path with what its commits count for."""
    lines = [line.strip() for line in paths.splitlines() if line.strip()]
    if len(set(lines)) > MAX_PATHS:
        raise ValueError(f"Too many paths: {len(set(lines))}, at most {MAX_PATHS}")
    try:
        numbers = [float(line) for line in weights.splitlines() if line.strip()] or [1.0] * len(lines)
    except ValueError:
        raise ValueError("Weights must be numbers, one per line") from None
    if len(numbers) != len(lines):
        raise ValueError(f"{len(lines)} paths but {len(numbers)} weights")
    weighed: dict[str, float] = {}
    for path, number in zip(lines, numbers):
        weighed.setdefault(path, number)
    return weighed


def score_people(
    histories: Iterable[tuple[float, list[dict[str, Any]]]], ignore: re.Pattern | None, now: datetime
) -> list[dict[str, Any]]:
    """
    Who knows the code best, first. A commit counts for more the fewer files it changed, the
    more recent it is and the more its path weighs: one sweep over the repository must not
    weigh as much as a fix to the very file.
    """
    scores: dict[str, float] = defaultdict(float)
    commits: dict[str, set[str]] = defaultdict(set)
    for weight, history in histories:
        for commit in history:
            # The account is null when GitHub does not know whose commit it is.
            login = ((commit.get("author") or {}).get("user") or {}).get("login")
            if not login or (ignore and ignore.search(commit["message"].split("\n", 1)[0])):
                continue
            age = max(0.0, (now - datetime.fromisoformat(commit["committedDate"])).total_seconds() / 86400)
            files = max(1, commit.get("changedFilesIfAvailable") or 1)
            scores[login] += weight * 0.5 ** (age / HALF_LIFE_DAYS) / sqrt(files)
            commits[login].add(commit["oid"])
    return [
        {"login": login, "score": score, "commits": len(commits[login])}
        for login, score in sorted(scores.items(), key=lambda item: (-item[1], item[0].lower()))
    ]


class GithubPathContributorsTool(Tool):
    def _read(self, paths: list[str], variables: dict[str, Any], sizes: bool) -> list[list[dict[str, Any]]]:
        """The latest commits at each path."""
        where = f"{variables['owner']}/{variables['repo']}"
        # Sizes are slow to come by: rather do without than ask again.
        with requests.Session() if sizes else retrying_session() as session:
            response = session.request(
                method="POST",
                headers={"Authorization": f"Bearer {resolve_access_token(self.runtime.credentials)}"},
                url="https://api.github.com/graphql",
                json={
                    "query": build_query(paths, sizes),
                    "variables": variables | {f"p{i}": path for i, path in enumerate(paths)},
                },
                timeout=SIZES_TIMEOUT if sizes else None,
            )
        if response.status_code != 200:
            handle_github_api_error(response, f"get the history of {where}")
        answer = response.json()
        # GraphQL answers 200 when it refuses, too.
        if answer.get("errors"):
            raise InvokeError("; ".join(e.get("message", str(e)) for e in answer["errors"]))
        # Null when the ref is unknown, empty when it is not a commit.
        histories = answer["data"]["repository"]["object"]
        if not histories:
            raise InvokeError(f"{variables['ref']} is not a commit, branch or tag of {where}")
        return [histories[f"p{i}"]["nodes"] for i in range(len(paths))]

    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        """
        Get who knows the code at some paths, by their latest commits
        """
        owner = tool_parameters.get("owner", "")
        repo = tool_parameters.get("repo", "")
        ref = tool_parameters.get("ref") or "HEAD"
        limit = min(max(int(tool_parameters.get("limit") or 30), 1), MAX_COMMITS)

        try:
            for name, value in (("owner", owner), ("repo", repo)):
                if not value:
                    raise ValueError(f"Please input {name}")
            weighed = parse_paths(tool_parameters.get("paths") or "", tool_parameters.get("weights") or "")
            pattern = tool_parameters.get("ignore_titles")
            try:
                ignore = re.compile(pattern, re.IGNORECASE) if pattern else None
            except re.error as e:
                raise ValueError(f"Ignored titles is not a regular expression: {e}") from None
        except ValueError as e:
            yield from report_failure(self, tool_parameters, str(e), people=[])
            return

        try:
            paths = list(weighed)
            variables = {"owner": owner, "repo": repo, "ref": ref, "limit": limit}
            histories: list[tuple[float, list[dict[str, Any]]]] = []
            for start in range(0, len(paths), PATHS_PER_QUERY):
                batch = paths[start : start + PATHS_PER_QUERY]
                try:
                    read = self._read(batch, variables, sizes=True)
                except Exception:
                    read = self._read(batch, variables, sizes=False)
                histories += zip((weighed[path] for path in batch), read)
            people = score_people(histories, ignore, datetime.now(timezone.utc))
            yield from report(self, json.dumps(people, ensure_ascii=False, indent=2), people=people)
        except InvokeError as e:
            yield from report_failure(self, tool_parameters, f"❌ {e}", people=[])
        except Exception as e:
            yield from report_failure(self, tool_parameters, f"❌ GitHub API request failed: {e}", people=[])
