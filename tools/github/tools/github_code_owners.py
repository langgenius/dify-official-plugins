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

# Where GitHub looks for the file, in its order.
LOCATIONS = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")
# As many files as GitHub lists for a pull request.
MAX_PATHS = 3000


class Rule:
    """One line of CODEOWNERS: a pattern, and the logins and teams it names, without the @."""

    def __init__(self, pattern: str, owners: list[str]):
        self.pattern = pattern
        self.owners = owners
        self._re = matcher(pattern)

    def matches(self, path: str) -> bool:
        return bool(self._re.match(path))


def matcher(pattern: str) -> re.Pattern[str]:
    """A pattern the way GitHub reads it, as gitignore does: anchored when it has a slash before its end."""
    p = pattern.replace("\\ ", " ")
    anchored = p.startswith("/") or "/" in p[:-1]
    p = p.removeprefix("/")
    folder = p.endswith("/")
    if folder:
        p = p[:-1]
    parts = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}
    body = "".join(parts.get(part, re.escape(part)) for part in re.split(r"(\*\*/|\*\*|\*|\?)", p))
    # What a pattern names is a file or a folder, but `docs/*` stops at the files in docs/.
    inside = "/.*" if folder else "" if p.endswith("/*") else "(?:/.*)?"
    return re.compile(f"{'^' if anchored else '(?:^|.*/)'}{body}{inside}$")


def parse(text: str) -> list[Rule]:
    rules = []
    for raw in text.split("\n"):
        line = re.sub(r"(?:^|\s)#.*", "", raw).strip()
        if not line:
            continue
        pattern, *owners = re.split(r"(?<!\\)\s+", line)
        # Email addresses are owners too, but not anyone a workflow can call by login.
        rules.append(Rule(pattern, [o[1:] for o in owners if o.startswith("@")]))
    return rules


def owners_of(rules: list[Rule], path: str, logins: set[str]) -> list[str]:
    """
    The owners of the last rule that matches, as GitHub has it. With `logins`, only those
    among them, and a rule that names none of them leaves the path to the rule before it.
    """
    for rule in reversed(rules):
        if not rule.matches(path):
            continue
        if not logins:
            return rule.owners
        owners = [o for o in rule.owners if o.lower() in logins]
        if owners:
            return owners
    return []


def words(value: Any) -> list[str]:
    return [w for w in re.split(r"[\s,]+", str(value or "")) if w]


class GithubCodeOwnersTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        """
        Get the owners of files by the repository's CODEOWNERS
        """
        owner = tool_parameters.get("owner", "")
        repo = tool_parameters.get("repo", "")
        ref = str(tool_parameters.get("ref") or "").strip()
        paths = list(dict.fromkeys(line.strip() for line in str(tool_parameters.get("paths") or "").splitlines()))
        paths = [p for p in paths if p]
        logins = {w.removeprefix("@").lower() for w in words(tool_parameters.get("logins"))}
        empty = {"file": "", "paths": []}

        for name, value in (("owner", owner), ("repo", repo)):
            if not value:
                yield from report_failure(self, tool_parameters, f"Please input {name}", **empty)
                return
        if len(paths) > MAX_PATHS:
            yield from report_failure(
                self,
                tool_parameters,
                f"Too many paths: {len(paths)}, at most {MAX_PATHS}",
                **empty,
            )
            return
        if not paths:
            yield from report(self, "[]", **empty)
            return

        try:
            headers = {
                "Accept": "application/vnd.github.raw+json",
                "Authorization": f"Bearer {resolve_access_token(self.runtime.credentials)}",
                "X-GitHub-Api-Version": "2022-11-28",
            }
            found, text = "", ""
            with retrying_session() as session:
                for location in LOCATIONS:
                    response = session.request(
                        method="GET",
                        headers=headers,
                        url=f"https://api.github.com/repos/{owner}/{repo}/contents/{location}",
                        params={"ref": ref} if ref else {},
                    )
                    if response.status_code == 404:
                        continue
                    if response.status_code != 200:
                        handle_github_api_error(response, f"read {location} of {owner}/{repo}")
                    found, text = location, response.text
                    break
            rules = parse(text)
            owned = [{"path": path, "owners": owners_of(rules, path, logins)} for path in paths]
            yield from report(
                self,
                json.dumps(owned, ensure_ascii=False, indent=2),
                file=found,
                paths=owned,
            )
        except InvokeError as e:
            yield from report_failure(self, tool_parameters, f"❌ {e}", **empty)
        except Exception as e:
            yield from report_failure(self, tool_parameters, f"❌ GitHub API request failed: {e}", **empty)
