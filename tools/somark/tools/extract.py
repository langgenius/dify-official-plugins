import json
import logging
import time
from typing import Any, Dict, Generator

from dify_plugin import Tool
from dify_plugin.entities.invoke_message import InvokeMessage
from dify_plugin.entities.tool import ToolInvokeMessage

from somark_client import (
    TIER_OXR,
    TIER_PRIVATE,
    ConfigError,
    Endpoint,
    SoMarkError,
    backoff_seconds,
    check_oxr_upload,
    describe_payload,
    message_of,
    new_idempotency_key,
    post_once,
    require_credential,
    task_error_of,
    task_status,
)
from somark_login import runtime_endpoint

logger = logging.getLogger(__name__)

# Default element formats
DEFAULT_ELEMENT_FORMATS = {
    "image": "url",
    "formula": "latex",
    "table": "html",
    "cs": "image",
}

# Supported element formats
SUPPORTED_ELEMENT_FORMATS = {
    "image": ["url", "base64", "none"],
    "formula": ["latex", "mathml", "ascii"],
    "table": ["markdown", "html", "image"],
    "cs": ["image"],
}

FEATURE_CONFIG_KEYS = (
    "enable_text_cross_page",
    "enable_table_cross_page",
    "enable_title_level_recognition",
    "enable_inline_image",
    "enable_table_image",
    "enable_image_understanding",
    "keep_header_footer",
)

# These two have rules of their own, see _switches.
PAGE_ROTATE_KEY = "enable_page_rotate"
WORD_TRACING_KEY = "enable_word_tracing"

# Dify reads every message of a plugin as one line of at most 5 MB (PLUGIN_STDIO_MAX_BUFFER_SIZE).
# A traced JSON over this size is sent as a file, which the SDK splits into small messages.
TRACED_JSON_MAX_BYTES = 4 * 1024 * 1024

# ---------- Time budget / retry / polling configuration ----------

# The whole invocation must end within the plugin's MAX_REQUEST_TIMEOUT (600s, see main.py).
TOTAL_BUDGET_SECONDS = 570

# Submit phase: retry rate limits (1101/1124), HTTP 429/5xx and transport failures.
# Every retry reuses the submission's Idempotency-Key, so no second task is created and nothing is charged twice.
SUBMIT_BUDGET_SECONDS = 180  # part of the total budget that submit retries may use
SUBMIT_BACKOFF_BASE_SECONDS = 1.0  # initial backoff duration
SUBMIT_BACKOFF_MAX_SECONDS = 10.0  # max backoff per attempt
SUBMIT_BACKOFF_JITTER_SECONDS = 0.5  # backoff jitter to avoid concurrent calls colliding
SUBMIT_REQUEST_TIMEOUT = 60  # timeout for a single submit request

# Poll phase: keep querying task status until success / failed / budget exhausted
POLL_INTERVAL_BASE_SECONDS = 2.0  # initial polling interval
POLL_INTERVAL_MAX_SECONDS = 10.0  # max polling interval for long tasks
POLL_INTERVAL_GROWTH = 1.5  # interval growth factor after each poll
POLL_REQUEST_TIMEOUT = 30  # timeout for a single status query request
POLL_MAX_TRANSIENT_FAILURES = 5  # consecutive temporary failures tolerated while polling


def _is_on(value: Any) -> bool:
    # The API takes only a JSON boolean, and a workflow variable may hold the text "true".
    return value is True or str(value).strip().lower() == "true"


def _switches(page_rotate: bool, word_tracing: bool, tier: str) -> Dict[str, bool]:
    """
    The page rotation and word tracing switches of a request.

    Rotation is sent even when off, as the server may rotate by default. A private deployment may be too old to
    know either key, so it only gets one that is on.
    """
    switches = {}
    if page_rotate or tier != TIER_PRIVATE:
        switches[PAGE_ROTATE_KEY] = page_rotate
    if word_tracing:
        switches[WORD_TRACING_KEY] = True
    return switches


def _split_chars(document: Any) -> tuple[Any, bool]:
    """The JSON output without the character boxes (`chars`) of its blocks, and whether it had any."""
    if not isinstance(document, dict) or not isinstance(document.get("pages"), list):
        return document, False
    found = False
    pages = []
    for page in document["pages"]:
        if isinstance(page, dict) and isinstance(page.get("blocks"), list):
            blocks = []
            for block in page["blocks"]:
                if isinstance(block, dict) and "chars" in block:
                    found = True
                    block = {k: v for k, v in block.items() if k != "chars"}
                blocks.append(block)
            page = {**page, "blocks": blocks}
        pages.append(page)
    return {**document, "pages": pages}, found


class ExtractTool(Tool):
    def _create_error_log(
        self,
        stage: str,
        message: str,
        data: Dict[str, Any] | None = None,
    ) -> ToolInvokeMessage:
        payload = {"stage": stage, "message": message}
        if data:
            payload.update(data)

        return self.create_log_message(
            label=f"SoMark Document Parser: {stage}",
            data=payload,
            status=InvokeMessage.LogMessage.LogStatus.ERROR,
        )

    def _create_info_log(
        self,
        stage: str,
        message: str,
        data: Dict[str, Any] | None = None,
    ) -> ToolInvokeMessage:
        payload = {"stage": stage, "message": message}
        if data:
            payload.update(data)

        return self.create_log_message(
            label=f"SoMark Document Parser: {stage}",
            data=payload,
            status=InvokeMessage.LogMessage.LogStatus.SUCCESS,
        )

    # ---------- SoMark async API ----------
    #
    # Called via `yield from`: the sub-generator yields progress logs along the way,
    # and finally uses `return value` to hand the result back to the `_invoke` main flow.

    def _submit_task(
        self,
        endpoint: Endpoint,
        files: Dict[str, Any],
        data: Dict[str, Any],
        deadline: float,
    ) -> Generator[ToolInvokeMessage, None, str]:
        """
        Submit a parsing task and return its task_id. Retryable failures (rate limit 1101/1124,
        HTTP 429/5xx, transport errors) are retried with exponential backoff within the submit budget,
        always with the same Idempotency-Key; other errors raise immediately.
        """
        idempotency_key = new_idempotency_key()
        submit_deadline = min(deadline, time.monotonic() + SUBMIT_BUDGET_SECONDS)
        attempt = 0

        yield self._create_info_log(
            stage="submit_task",
            message="Submitting file to SoMark async pipeline",
            data={"tier": endpoint.tier, "host": endpoint.host},
        )

        while True:
            try:
                payload = post_once(
                    endpoint,
                    "/parse/async",
                    data,
                    files,
                    idempotency_key=idempotency_key,
                    timeout=SUBMIT_REQUEST_TIMEOUT,
                )
            except SoMarkError as e:
                if not e.retryable:
                    raise
                wait = backoff_seconds(
                    attempt,
                    SUBMIT_BACKOFF_BASE_SECONDS,
                    SUBMIT_BACKOFF_MAX_SECONDS,
                    SUBMIT_BACKOFF_JITTER_SECONDS,
                )
                if time.monotonic() + wait > submit_deadline:
                    if e.is_rate_limit:
                        raise SoMarkError(
                            "SoMark service is currently busy (rate limit). "
                            "Please retry later or reduce workflow concurrency "
                            f"(gave up after {attempt + 1} attempts: {e})",
                            code=e.code,
                            status=e.status,
                            reason=e.reason,
                        ) from e
                    raise SoMarkError(
                        f"{e} (gave up after {attempt + 1} attempts)",
                        code=e.code,
                        status=e.status,
                        reason=e.reason,
                    ) from e
                logger.info(
                    "SoMark submit failed temporarily, retrying in %.2fs (attempt %d): %s",
                    wait,
                    attempt + 1,
                    e,
                )
                yield self._create_info_log(
                    stage="submit_task",
                    message=(
                        f"SoMark is busy (rate limit), backing off {wait:.2f}s before retry"
                        if e.is_rate_limit
                        else f"Temporary failure, retrying in {wait:.2f}s: {e}"
                    ),
                    data={"attempt": attempt + 1, "wait_seconds": round(wait, 2)},
                )
                time.sleep(wait)
                attempt += 1
                continue

            data_block = payload.get("data")
            task_id = data_block.get("task_id") if isinstance(data_block, dict) else None
            if not task_id:
                raise SoMarkError(
                    f"SoMark response is missing data.task_id: {describe_payload(payload)}"
                )
            yield self._create_info_log(
                stage="submit_task",
                message="Task submitted successfully",
                data={"task_id": task_id, "attempts": attempt + 1},
            )
            return str(task_id)

    def _poll_task(
        self,
        endpoint: Endpoint,
        task_id: str,
        deadline: float,
    ) -> Generator[ToolInvokeMessage, None, Dict[str, Any]]:
        """
        Poll task status until success / failed / budget exhausted, and return the outputs.
        Statuses are compared case-insensitively. A task reported as success but without its result
        yet is polled again. Temporary failures are tolerated up to POLL_MAX_TRANSIENT_FAILURES in a row.
        """
        interval = POLL_INTERVAL_BASE_SECONDS
        started_at = time.monotonic()
        poll_count = 0
        transient_failures = 0

        yield self._create_info_log(
            stage="poll_task",
            message="Polling task status",
            data={"task_id": task_id},
        )

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(interval, remaining))
            poll_count += 1

            try:
                payload = post_once(
                    endpoint,
                    "/parse/async_check",
                    {"task_id": task_id},
                    timeout=POLL_REQUEST_TIMEOUT,
                )
            except SoMarkError as e:
                if not e.retryable:
                    raise
                transient_failures += 1
                if transient_failures > POLL_MAX_TRANSIENT_FAILURES:
                    raise SoMarkError(
                        f"{e} (gave up after {transient_failures} failed status checks in a row)",
                        code=e.code,
                        status=e.status,
                        reason=e.reason,
                    ) from e
                yield self._create_info_log(
                    stage="poll_task",
                    message=f"Temporary failure while checking task status, will check again: {e}",
                    data={"task_id": task_id, "consecutive_failures": transient_failures},
                )
                interval = min(interval * POLL_INTERVAL_GROWTH, POLL_INTERVAL_MAX_SECONDS)
                continue
            transient_failures = 0

            data_block = payload.get("data") if isinstance(payload.get("data"), dict) else {}
            status = task_status(data_block)
            elapsed = round(time.monotonic() - started_at, 1)

            if status == "failed":
                detail = task_error_of(data_block) or message_of(payload) or "task failed"
                raise SoMarkError(f"SoMark task {task_id} failed: {detail}")

            result = data_block.get("result")
            if status == "success" and isinstance(result, dict):
                yield self._create_info_log(
                    stage="poll_task",
                    message=f"Task completed in {elapsed}s",
                    data={
                        "task_id": task_id,
                        "polls": poll_count,
                        "elapsed_seconds": elapsed,
                    },
                )
                outputs = result.get("outputs")
                return outputs if isinstance(outputs, dict) else {}

            # waiting / queuing / processing / converting, or success without its result yet
            status_text = (
                "finished, waiting for its result" if status == "success" else status or "unknown"
            )
            yield self._create_info_log(
                stage="poll_task",
                message=f"Task status: {status_text} ({elapsed}s elapsed, next check in {interval:.1f}s)",
                data={
                    "task_id": task_id,
                    "status": status,
                    "poll": poll_count,
                    "elapsed_seconds": elapsed,
                    "next_interval_seconds": round(interval, 2),
                },
            )
            interval = min(interval * POLL_INTERVAL_GROWTH, POLL_INTERVAL_MAX_SECONDS)

        raise SoMarkError(
            f"SoMark task {task_id} did not finish within the plugin's {TOTAL_BUDGET_SECONDS}s time limit. "
            "Large documents may need to be split, or retried later"
        )

    # ---------- Tool main flow ----------

    def _invoke(
        self, tool_parameters: Dict[str, Any]
    ) -> Generator[ToolInvokeMessage, None, None]:
        """
        Invoke the SoMark extraction tool via the async pipeline:
          1. POST /parse/async         -- submit the file and get task_id (Idempotency-Key, retry with backoff)
          2. POST /parse/async_check   -- poll task status until success / failed / budget exhausted
        """
        deadline = time.monotonic() + TOTAL_BUDGET_SECONDS

        # Get the file parameter
        file = tool_parameters.get("file")
        if not file:
            yield self.create_text_message("Error: No file provided.")
            return

        # Get the output_formats parameter (single choice: markdown / json / both)
        output_format_choice = (tool_parameters.get("output_formats") or "both").strip().lower()
        if output_format_choice == "markdown":
            output_formats = ["markdown"]
        elif output_format_choice == "json":
            output_formats = ["json"]
        else:
            output_formats = ["markdown", "json"]

        page_rotate = _is_on(tool_parameters.get(f"feature_config_{PAGE_ROTATE_KEY}"))
        word_tracing = _is_on(tool_parameters.get(f"feature_config_{WORD_TRACING_KEY}"))
        # The character boxes only exist in the JSON output.
        if word_tracing and "json" not in output_formats:
            output_formats.append("json")

        # Get the element_formats parameter
        element_formats = {
            "image": tool_parameters.get("element_formats_image")
            or DEFAULT_ELEMENT_FORMATS["image"],
            "formula": tool_parameters.get("element_formats_formula")
            or DEFAULT_ELEMENT_FORMATS["formula"],
            "table": tool_parameters.get("element_formats_table")
            or DEFAULT_ELEMENT_FORMATS["table"],
            "cs": tool_parameters.get("element_formats_cs")
            or DEFAULT_ELEMENT_FORMATS["cs"],
        }
        for k, v in element_formats.items():
            if v not in SUPPORTED_ELEMENT_FORMATS[k]:
                supported_values = ", ".join(SUPPORTED_ELEMENT_FORMATS[k])
                error_msg = (
                    f"Invalid element_formats_{k} value '{v}'. "
                    f"Supported values: {supported_values}."
                )
                yield self._create_error_log(
                    stage="validate_parameters",
                    message=error_msg,
                    data={
                        "parameter": f"element_formats_{k}",
                        "value": v,
                        "supported_values": SUPPORTED_ELEMENT_FORMATS[k],
                    },
                )
                raise ValueError(error_msg)

        # Get the feature_config parameter. Unset options are not sent: the service applies its defaults.
        feature_config = {}
        for key in FEATURE_CONFIG_KEYS:
            value = tool_parameters.get(f"feature_config_{key}")
            if value is not None:
                feature_config[key] = value

        # Resolve the tier (official / oxr / private) and its credential from the credential Dify selected:
        # the API Key, or else the SoMark sign-in
        try:
            endpoint = runtime_endpoint(self.runtime)
            require_credential(endpoint)
        except ConfigError as e:
            yield self._create_error_log(stage="resolve_endpoint", message=str(e))
            raise

        feature_config.update(_switches(page_rotate, word_tracing, endpoint.tier))
        if endpoint.tier == TIER_OXR and (page_rotate or word_tracing):
            yield self._create_info_log(
                stage="validate_parameters",
                message=(
                    "The OXR Free API ignores page rotation and word tracing. Use the SoMark API for them. "
                    "/ OXR Free API 会忽略页面方向矫正和字符级回溯，请改用 SoMark API"
                ),
            )

        filename = file.filename or "upload"
        blob = file.blob

        # The OXR Free API refuses files over its limits before anything is uploaded
        if endpoint.tier == TIER_OXR:
            try:
                check_oxr_upload(filename, blob, file.extension)
            except SoMarkError as e:
                yield self._create_error_log(
                    stage="check_upload",
                    message=str(e),
                    data={"file_name": filename, "size_bytes": len(blob)},
                )
                raise

        # Build the request body. The credential is added by post_once: only when there is one.
        files = {"file": (filename, blob, file.mime_type or "application/octet-stream")}
        data: Dict[str, Any] = {
            "output_formats": output_formats,
            "element_formats": json.dumps(element_formats, ensure_ascii=False),
        }
        if feature_config:
            data["feature_config"] = json.dumps(feature_config, ensure_ascii=False)

        # Submit the task
        try:
            task_id = yield from self._submit_task(endpoint, files, data, deadline)
        except SoMarkError as e:
            error_msg = str(e)
            logger.error(error_msg)
            yield self._create_error_log(stage="submit_task", message=error_msg)
            raise

        logger.info("SoMark task submitted: task_id=%s", task_id)

        # Poll the task status
        try:
            outputs = yield from self._poll_task(endpoint, task_id, deadline)
        except SoMarkError as e:
            error_msg = str(e)
            logger.error(error_msg)
            yield self._create_error_log(
                stage="poll_task",
                message=error_msg,
                data={"task_id": task_id},
            )
            raise

        # Parse outputs
        md_content = ""
        json_content = ""
        json_file = b""

        if isinstance(outputs, dict):
            md_value = outputs.get("markdown")
            if isinstance(md_value, str) and md_value.strip():
                md_content = md_value
            json_value = outputs.get("json")
            if json_value not in (None, "", [], {}):
                plain, has_chars = _split_chars(json_value)
                if has_chars:
                    # Without the spaces: they would add a quarter to the numbers of every character.
                    json_content = json.dumps(json_value, ensure_ascii=False, separators=(",", ":"))
                    if len(json_content.encode("utf-8")) > TRACED_JSON_MAX_BYTES:
                        json_file = json_content.encode("utf-8")
                        json_content = json.dumps(plain, ensure_ascii=False)
                    # The boxes are sent once, in json_str or the file.
                    outputs = {**outputs, "json": plain}
                else:
                    json_content = json.dumps(json_value, ensure_ascii=False)
                    if word_tracing:
                        yield self._create_info_log(
                            stage="parse_response",
                            message=(
                                "Word tracing was requested but the result has no character boxes (`chars`). "
                                "This SoMark service or file may not support it. "
                                "/ 已开启字符级回溯，但结果里没有逐字坐标（chars），该 SoMark 服务或文件可能不支持"
                            ),
                            data={"task_id": task_id},
                        )

        if not md_content and not json_content:
            error_msg = "SoMark response has no outputs"
            yield self._create_error_log(
                stage="parse_response",
                message=error_msg,
                data={"task_id": task_id},
            )
            raise RuntimeError(error_msg)

        if json_content:
            yield self.create_variable_message("json_str", json_content)
        if json_file:
            yield self._create_info_log(
                stage="parse_response",
                message=(
                    "The JSON with character boxes is too large for json_str. It is in the output file, and json_str "
                    "leaves the boxes out. / 带逐字坐标的 JSON 过大，已放到输出文件（files）里，json_str 不含逐字坐标"
                ),
                data={"task_id": task_id, "size_bytes": len(json_file)},
            )
            yield self.create_blob_message(
                json_file,
                meta={"mime_type": "application/json", "filename": f"{filename.rsplit('.', 1)[0]}.json"},
            )
        if md_content:
            yield self.create_variable_message("markdown", md_content)

        yield self.create_json_message(
            {
                "task_id": task_id,
                "outputs": outputs,
            }
        )
