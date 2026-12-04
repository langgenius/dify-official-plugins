"""Mail requests and attachment uploads shared by the draft tools."""

import base64
import mimetypes
import os
import re
from typing import Any
from urllib.parse import unquote, urlsplit

import requests
from dify_plugin.file.file import File

from tools.graph_client import GraphContext, segment

DIRECT_UPLOAD_LIMIT = 3 * 1024 * 1024
MAX_ATTACHMENT_SIZE = 25 * 1024 * 1024
UPLOAD_CHUNK_SIZE = 2 * 1024 * 1024


class MailError(Exception):
    """A mail operation failed without exposing credentials or upload URLs."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def graph_request(
    graph: GraphContext,
    method: str,
    path: str,
    *,
    expected: tuple[int, ...],
    timeout: int = 30,
    **kwargs,
):
    response = getattr(requests, method)(
        f"{graph.mailbox_base}/{path}",
        headers={"Authorization": f"Bearer {graph.access_token}"},
        timeout=timeout,
        allow_redirects=False,
        **kwargs,
    )
    if response.status_code not in expected:
        try:
            error = response.json().get("error") or {}
            detail = f"{error.get('code') or ''}: {error.get('message') or ''}".strip(": ")
        except (ValueError, AttributeError):
            detail = ""
        detail = detail.replace(graph.access_token, "[redacted]") if graph.access_token else detail
        detail = re.sub(r"https?://\S+", "[URL omitted]", detail)[:500]
        raise MailError(
            f"Microsoft Graph error {response.status_code}: {detail}".rstrip(": "),
            status=response.status_code,
        )
    return response


def response_object(response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError:
        raise MailError("Microsoft Graph returned an invalid JSON response.") from None
    if not isinstance(data, dict):
        raise MailError("Microsoft Graph returned an invalid response object.")
    return data


def _validate_size(graph: GraphContext, size: int) -> None:
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise MailError("Attachment size must be a nonnegative number of bytes.")
    if size > MAX_ATTACHMENT_SIZE:
        raise MailError("File too large. The maximum attachment size is 25 MB (26,214,400 bytes).")
    if size >= DIRECT_UPLOAD_LIMIT and urlsplit(graph.api_base).hostname in {
        "graph.microsoft.us",
        "dod-graph.microsoft.us",
    }:
        raise MailError(
            "Microsoft Graph does not support large attachment uploads in US Government or DoD clouds."
        )


def validate_attachments(graph: GraphContext, files: Any) -> None:
    if not isinstance(files, list):
        raise MailError("Attachments must be a list of files.")
    for file in files:
        if not hasattr(file, "filename"):
            raise MailError("Attachments must contain files.")
        size = getattr(file, "size", None)
        if size is not None:
            _validate_size(graph, size)


def upload_attachment(
    graph: GraphContext, draft_id: str, file: Any, name: str = ""
) -> dict[str, Any]:
    if isinstance(file, File):
        # Keep downloaded bytes out of the caller's list after this upload finishes.
        file = file.model_copy()
    try:
        content = file.blob
    except Exception:
        # File download exceptions can contain a signed Dify file URL.
        raise MailError(
            "Could not read the attachment. Check that the file is accessible."
        ) from None
    if isinstance(content, str):
        content = content.encode("utf-8")
    if not isinstance(content, bytes):
        raise MailError("The attachment did not contain file bytes.")
    size = len(content)
    _validate_size(graph, size)
    filename = file.filename or ""
    extension = getattr(file, "extension", None)
    if not isinstance(filename, str) or (extension is not None and not isinstance(extension, str)):
        raise MailError("Attachment filename and extension must be text.")
    filename = os.path.basename(filename.strip()) or "attachment"
    if extension and not filename.endswith(extension):
        filename += extension
    name = os.path.basename(name.strip()) or filename
    content_type = (
        getattr(file, "mime_type", None)
        or mimetypes.guess_type(name)[0]
        or "application/octet-stream"
    )
    path = f"messages/{segment(draft_id)}/attachments"
    if size < DIRECT_UPLOAD_LIMIT:
        response = graph_request(
            graph,
            "post",
            path,
            expected=(200, 201),
            timeout=60,
            json={
                "@odata.type": "#microsoft.graph.fileAttachment",
                "name": name,
                "contentType": content_type,
                "contentBytes": base64.b64encode(content).decode("ascii"),
                "size": size,
            },
        )
        attachment = response_object(response)
        if not attachment.get("id"):
            raise MailError(
                "The attachment upload returned no ID. Check the draft before retrying."
            )
        return attachment

    session = response_object(
        graph_request(
            graph,
            "post",
            f"{path}/createUploadSession",
            expected=(201,),
            json={
                "AttachmentItem": {
                    "attachmentType": "file",
                    "name": name,
                    "size": size,
                    "contentType": content_type,
                }
            },
        )
    )
    upload_url = session.get("uploadUrl")
    if not isinstance(upload_url, str):
        raise MailError("Microsoft Graph returned no attachment upload URL.")
    try:
        parsed = urlsplit(upload_url)
    except ValueError:
        raise MailError("Microsoft Graph returned an invalid attachment upload URL.") from None
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise MailError("Microsoft Graph returned an invalid attachment upload URL.")

    offset = 0
    while offset < size:
        end = min(offset + UPLOAD_CHUNK_SIZE, size)
        try:
            # The upload URL is already authorized; never attach the Graph bearer token.
            response = requests.put(
                upload_url,
                headers={
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(end - offset),
                    "Content-Range": f"bytes {offset}-{end - 1}/{size}",
                },
                data=content[offset:end],
                timeout=60,
                allow_redirects=False,
            )
        except requests.exceptions.RequestException:
            raise MailError(
                "Attachment upload interrupted. Check the draft before retrying."
            ) from None
        if response.status_code == 201:
            if end != size:
                raise MailError("Attachment upload finished before all file bytes were sent.")
            location = response.headers.get("Location", "")
            try:
                location_path = urlsplit(location).path
            except ValueError:
                location_path = ""
            match = re.search(r"/Attachments\('([^']+)'\)$", location_path, re.IGNORECASE)
            if not match:
                raise MailError(
                    "Attachment uploaded, but its ID was not returned. Check the draft before retrying."
                )
            return {
                "id": unquote(match.group(1)),
                "name": name,
                "size": size,
                "contentType": content_type,
                "isInline": False,
            }
        if response.status_code != 200:
            raise MailError(
                f"Attachment upload failed (HTTP {response.status_code}). Check the draft before retrying."
            )
        ranges = response_object(response).get("nextExpectedRanges")
        try:
            next_offset = int(ranges[0].split("-")[0])
        except (TypeError, IndexError, KeyError, ValueError, AttributeError):
            raise MailError("Attachment upload returned an invalid next byte range.") from None
        if next_offset != end or end == size:
            raise MailError("Attachment upload did not confirm the expected byte range.")
        offset = next_offset
    raise MailError("Attachment upload did not finish.")
