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


# GitHub lists at most 3000 files of a pull request, 100 to a page.
MAX_PAGES = 30


class GithubPullFilesTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        """
        Get the list of files changed in a pull request
        """
        owner = tool_parameters.get("owner", "")
        repo = tool_parameters.get("repo", "")
        pull_number = tool_parameters.get("pull_number")
        per_page = int(tool_parameters.get("per_page") or 30)
        page = int(tool_parameters.get("page") or 1)
        include_patch = tool_parameters.get("include_patch", False)
        all_pages = tool_parameters.get("all_pages", False)
        if all_pages:
            per_page, page = 100, 1

        if not owner:
            yield from report_failure(self, tool_parameters, "Please input owner", changed_files=[], next_page=0)
            return
        if not repo:
            yield from report_failure(self, tool_parameters, "Please input repo", changed_files=[], next_page=0)
            return
        if not pull_number:
            yield from report_failure(self, tool_parameters, "Please input pull_number", changed_files=[], next_page=0)
            return

        try:
            access_token = resolve_access_token(self.runtime.credentials)
            headers = {
                "Content-Type": "application/vnd.github+json",
                "Authorization": f"Bearer {access_token}",
                "X-GitHub-Api-Version": "2022-11-28",
            }
            s = retrying_session()
            api_domain = "https://api.github.com"
            url = f"{api_domain}/repos/{owner}/{repo}/pulls/{int(pull_number)}/files"

            params = {"per_page": per_page, "page": page}
            response = s.request(method="GET", headers=headers, url=url, params=params)

            files_data = []
            while response.status_code == 200:
                files_data += response.json()
                if not all_pages or "next" not in response.links or params["page"] == MAX_PAGES:
                    break
                params = {**params, "page": params["page"] + 1}
                response = s.request(method="GET", headers=headers, url=url, params=params)

            if response.status_code == 200:
                files = []
                for file in files_data:
                    file_info = {
                        "filename": file.get("filename", ""),
                        "status": file.get("status", ""),  # added, removed, modified, renamed, copied, changed, unchanged
                        "additions": file.get("additions", 0),
                        "deletions": file.get("deletions", 0),
                        "changes": file.get("changes", 0),
                        "blob_url": file.get("blob_url", ""),
                        "raw_url": file.get("raw_url", ""),
                        "sha": file.get("sha") or "",
                    }

                    # Include previous filename for renamed files
                    if file.get("previous_filename"):
                        file_info["previous_filename"] = file.get("previous_filename")

                    # Include patch content if requested
                    if include_patch and file.get("patch"):
                        file_info["patch"] = file.get("patch", "")

                    files.append(file_info)

                s.close()

                result = {
                    "total_files": len(files),
                    "page": page,
                    "next_page": params["page"] + 1 if "next" in response.links else None,
                    "files": files,
                }

                text = json.dumps(result, ensure_ascii=False, indent=2)
                yield from report(self, text, changed_files=files, next_page=result["next_page"] or 0)
            else:
                handle_github_api_error(response, f"get files for pull request {owner}/{repo}#{pull_number}")
        except InvokeError as e:
            yield from report_failure(self, tool_parameters, f"❌ {str(e)}", changed_files=[], next_page=0)
        except Exception as e:
            yield from report_failure(self, tool_parameters, f"❌ GitHub API request failed: {e}", changed_files=[], next_page=0)
