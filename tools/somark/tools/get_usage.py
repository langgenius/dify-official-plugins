import logging
import time
from typing import Any, Dict, Generator

from dify_plugin import Tool
from dify_plugin.entities.invoke_message import InvokeMessage
from dify_plugin.entities.tool import ToolInvokeMessage

from somark_client import (
    ConfigError,
    ParameterError,
    SoMarkError,
    backoff_seconds,
    parse_usage,
    post_once,
    require_usage_credential,
    usage_filters,
)
from somark_login import runtime_endpoint

logger = logging.getLogger(__name__)

USAGE_REQUEST_TIMEOUT = 30  # timeout for a single /usage request
# Retries after the first request, as in the SoMark CLI (max_retries=2). A usage query changes nothing,
# so sending it again is always safe.
USAGE_MAX_RETRIES = 2

# The numbers a workflow can use directly, as tool output variables. None values are not sent.
USAGE_VARIABLES = (
    "remaining_paid_pages",
    "remaining_free_pages_today",
    "remaining_free_pages_this_month",
    "daily_free_limit",
    "monthly_free_limit",
    "dashboard_url",
    "usage",
)


def usage_summary(usage: Dict[str, Any]) -> str:
    """Plain text of a usage answer, for the chat and for an agent to read."""
    lines = [
        "Remaining pages are for the whole account. Used pages count successful parses, by submission date.",
        f"Paid pages remaining: {usage['remaining_paid_pages']:,}",
        f"Free pages remaining today: {usage['remaining_free_pages_today']:,}",
        f"Free pages remaining this month: {usage['remaining_free_pages_this_month']:,}",
    ]
    if usage.get("daily_free_limit") is not None:
        lines.append(f"Daily free limit: {usage['daily_free_limit']:,}")
    if usage.get("monthly_free_limit") is not None:
        lines.append(f"Monthly free limit: {usage['monthly_free_limit']:,}")
    if usage.get("dashboard_url"):
        lines.append(f"Dashboard: {usage['dashboard_url']}")
    block = usage.get("usage")
    if isinstance(block, dict):
        window = block.get("range") or {}
        start = window.get("start_date") or "the beginning"
        end = window.get("end_date") or "today"
        lines.append(f"Pages used from {start} to {end}: {block['total_pages']:,}")
        for project in block.get("projects") or []:
            name = project.get("project_name") or "(unnamed)"
            lines.append(f"  - {name} [{project.get('project_id')}]: {project['total_pages']:,}")
    return "\n".join(lines)


class GetUsageTool(Tool):
    def _log(self, message: str, data: Dict[str, Any] | None = None, error: bool = False) -> ToolInvokeMessage:
        status = InvokeMessage.LogMessage.LogStatus.ERROR if error else InvokeMessage.LogMessage.LogStatus.SUCCESS
        return self.create_log_message(
            label="SoMark Usage",
            data={"message": message, **(data or {})},
            status=status,
        )

    def _invoke(self, tool_parameters: Dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        """
        Query /usage: remaining pages of the whole account, and the pages each project used.
        project_id, start_date and end_date filter the used pages only. Consumes no quota.
        """
        try:
            endpoint = runtime_endpoint(self.runtime)
            require_usage_credential(endpoint)
            filters = usage_filters(
                tool_parameters.get("project_id"),
                tool_parameters.get("start_date"),
                tool_parameters.get("end_date"),
            )
        except (ConfigError, ParameterError) as e:
            yield self._log(str(e), error=True)
            raise

        attempt = 0
        while True:
            try:
                payload = post_once(endpoint, "/usage", filters, timeout=USAGE_REQUEST_TIMEOUT)
                break
            except SoMarkError as e:
                if not e.retryable or attempt >= USAGE_MAX_RETRIES:
                    message = f"SoMark usage query failed: {e}"
                    logger.error(message)
                    yield self._log(message, {"attempts": attempt + 1}, error=True)
                    raise SoMarkError(message, code=e.code, status=e.status, reason=e.reason) from e
                wait = backoff_seconds(attempt)
                yield self._log(
                    f"Temporary failure, retrying in {wait:.2f}s: {e}",
                    {"attempt": attempt + 1, "wait_seconds": round(wait, 2)},
                )
                time.sleep(wait)
                attempt += 1

        usage = parse_usage(payload, endpoint)
        for name in USAGE_VARIABLES:
            if usage.get(name) is not None:
                yield self.create_variable_message(name, usage[name])
        yield self.create_text_message(usage_summary(usage))
        yield self.create_json_message(usage)
