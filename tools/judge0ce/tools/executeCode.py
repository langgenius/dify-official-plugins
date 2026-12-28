import json
import time
from typing import Any, Generator
from urllib.parse import urlparse

import requests
from httpx import post
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin import Tool

RAPIDAPI_BASE_URL = "https://judge0-ce.p.rapidapi.com"
# Judge0 status ids 1 (In Queue) and 2 (Processing): the submission has no result yet.
PENDING_STATUS_IDS = (1, 2)
POLL_INTERVAL_SECONDS = 1
POLL_DEADLINE_SECONDS = 60


class ExecuteCodeTool(Tool):
    def _invoke(
        self, tool_parameters: dict[str, Any]
    ) -> Generator[ToolInvokeMessage, None, None]:
        """
        invoke tools
        """
        api_key = self.runtime.credentials.get("X-RapidAPI-Key")
        base_url = (self.runtime.credentials.get("base_url") or "").strip().rstrip("/")
        if not base_url:
            base_url = RAPIDAPI_BASE_URL
        if urlparse(base_url).scheme not in ("http", "https"):
            yield self.create_text_message(
                "The Judge0 API base URL must start with http:// or https://."
            )
            return
        if base_url == RAPIDAPI_BASE_URL:
            if not api_key:
                yield self.create_text_message("Judge0 CE RapidAPI key is required.")
                return
            auth_headers = {
                "X-RapidAPI-Key": api_key,
                "X-RapidAPI-Host": urlparse(RAPIDAPI_BASE_URL).hostname,
            }
        else:
            # A self-hosted Judge0 reads its AUTHN_TOKEN from X-Auth-Token.
            auth_headers = {"X-Auth-Token": api_key} if api_key else {}
        querystring = {"base64_encoded": "false", "fields": "*"}
        headers = {"Content-Type": "application/json", **auth_headers}
        payload = {
            "language_id": tool_parameters["language_id"],
            "source_code": tool_parameters["source_code"],
            "stdin": tool_parameters.get("stdin", ""),
        }
        # Judge0 compares the output with any expected_output it gets, an empty one too.
        for name in ("expected_output", "additional_files"):
            if tool_parameters.get(name):
                payload[name] = tool_parameters[name]
        response = post(
            f"{base_url}/submissions",
            data=json.dumps(payload),
            headers=headers,
            params=querystring,
        )
        if response.status_code != 201:
            raise Exception(response.text)
        token = response.json()["token"]
        url = f"{base_url}/submissions/{token}"
        deadline = time.monotonic() + POLL_DEADLINE_SECONDS
        while True:
            try:
                poll_response = requests.get(url, headers=auth_headers, timeout=10)
            except requests.exceptions.RequestException as exc:
                yield self.create_text_message(
                    f"An error occurred while invoking the tool: {exc}."
                )
                return
            if poll_response.status_code != 200:
                yield self.create_text_message(
                    text=f"Error retrieving submission details: {poll_response.text}"
                )
                return
            result = poll_response.json()
            status = result.get("status") or {}
            if status.get("id") not in PENDING_STATUS_IDS:
                break
            if time.monotonic() >= deadline:
                yield self.create_text_message(
                    text=f"Submission {token} is still {status.get('description', 'pending')} after {POLL_DEADLINE_SECONDS} seconds."
                )
                return
            time.sleep(POLL_INTERVAL_SECONDS)
        elapsed = f"{result['time']} seconds" if result.get("time") is not None else "N/A"
        memory = f"{result['memory']} KB" if result.get("memory") is not None else "N/A"
        yield self.create_text_message(
            text=(
                f"stdout: {result.get('stdout', '')}\n"
                f"stderr: {result.get('stderr', '')}\n"
                f"compile_output: {result.get('compile_output', '')}\n"
                f"message: {result.get('message', '')}\n"
                f"status: {result['status']['description']}\n"
                f"time: {elapsed}\n"
                f"memory: {memory}"
            )
        )
