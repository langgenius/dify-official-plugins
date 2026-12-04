"""Create native Outlook reply/forward drafts and optionally send them."""

import html
import re
from email.utils import getaddresses
from typing import Any

import requests

from tools.graph_client import (
    GraphAuthError,
    address_of,
    resolve_graph_context,
    segment,
)
from tools.mail_client import (
    MailError,
    graph_request,
    response_object,
    upload_attachment,
    validate_attachments,
)


def _recipients(value: Any) -> list[dict[str, Any]]:
    if value is None or value == "":
        return []
    if not isinstance(value, str) or "\r" in value or "\n" in value:
        raise ValueError("Recipients must be comma-separated email addresses.")
    if not value.strip(" ,\t"):
        return []
    addresses = [(name, address) for name, address in getaddresses([value]) if name or address]
    if not addresses:
        raise ValueError("Recipients must be comma-separated email addresses.")
    recipients = []
    seen = set()
    for name, address in addresses:
        if address.count("@") != 1 or not all(address.split("@")) or re.search(r"[\s<>]", address):
            raise ValueError("Recipients must be comma-separated email addresses.")
        if address.casefold() in seen:
            continue
        seen.add(address.casefold())
        recipient = {"address": address}
        if name:
            recipient["name"] = name
        recipients.append({"emailAddress": recipient})
    return recipients


def _comment_html(comment: str) -> str:
    text = html.escape(comment.replace("\r\n", "\n").replace("\r", "\n"))
    return "".join(
        "<p>" + paragraph.replace("\n", "<br>") + "</p>"
        for paragraph in re.split(r"\n(?:[ \t]*\n)+", text)
    )


def _draft_outputs(draft: dict[str, Any]) -> dict[str, Any]:
    return {
        "draft_id": draft.get("id") or "",
        "subject": draft.get("subject") or "",
        "to": [address_of(r)[1] for r in draft.get("toRecipients") or []],
        "cc": [address_of(r)[1] for r in draft.get("ccRecipients") or []],
        "conversation_id": draft.get("conversationId") or "",
        "web_link": draft.get("webLink") or "",
    }


def invoke_message_action(tool, parameters: dict[str, Any], action: str):
    tool._out.update(**_draft_outputs({}), sent=False, success=False, error="")
    stage = "preparing the draft"
    try:
        message_id = parameters.get("message_id")
        comment = parameters.get("comment")
        body_type = parameters.get("body_type", "text")
        if body_type is None:
            body_type = "text"
        if isinstance(body_type, str):
            body_type = body_type.strip().lower() or "text"
        send = parameters.get("send", False)
        if not isinstance(message_id, str) or not message_id.strip():
            raise ValueError("Message ID is required.")
        if not isinstance(comment, str) or not comment.strip():
            raise ValueError("Comment is required; provide only the new reply or forward text.")
        if body_type not in ("text", "html"):
            raise ValueError("Body type must be text or html.")
        if not isinstance(send, bool):
            raise ValueError("Send must be a boolean; use true only when the user asks to send.")
        additional_to = _recipients(parameters.get("additional_to"))
        additional_cc = _recipients(parameters.get("additional_cc"))
        payload: dict[str, Any] = {
            "comment": _comment_html(comment) if body_type == "text" else comment
        }
        if action == "createForward":
            recipients = _recipients(parameters.get("to_recipients"))
            if not recipients:
                raise ValueError("To recipients are required for forwarding.")
            payload["toRecipients"] = recipients

        graph = resolve_graph_context(
            tool.runtime.credentials, parameters.get("mailbox"), tool=tool
        )
        files = parameters.get("attachments")
        if files is None:
            files = []
        if isinstance(files, list):
            # Dify wraps an unfilled optional file input as [None] or [""].
            files = [file for file in files if file is not None and file != ""]
        validate_attachments(graph, files)
        stage = "creating the draft"
        draft = response_object(
            graph_request(
                graph,
                "post",
                f"messages/{segment(message_id)}/{action}",
                expected=(200, 201),
                json=payload,
            )
        )
        tool._out.update(_draft_outputs(draft))
        draft_id = tool._out["draft_id"]
        if not draft_id:
            raise MailError("Draft creation returned no ID. Check Drafts before retrying.")
        path = f"messages/{segment(draft_id)}"
        to = list(draft.get("toRecipients") or [])
        cc = list(draft.get("ccRecipients") or [])
        seen = {address_of(recipient)[1].casefold() for recipient in to + cc}
        for target, additions in ((to, additional_to), (cc, additional_cc)):
            for recipient in additions:
                address = address_of(recipient)[1].casefold()
                if address not in seen:
                    target.append(recipient)
                    seen.add(address)
        if to != (draft.get("toRecipients") or []) or cc != (draft.get("ccRecipients") or []):
            stage = "updating the draft recipients"
            updated = response_object(
                graph_request(
                    graph,
                    "patch",
                    path,
                    expected=(200,),
                    json={"toRecipients": to, "ccRecipients": cc},
                )
            )
            draft.update(toRecipients=to, ccRecipients=cc)
            draft.update(updated, id=draft_id)
            tool._out.update(_draft_outputs(draft))

        stage = "adding attachments"
        for file in files:
            upload_attachment(graph, draft_id, file)
        if send:
            stage = "sending the draft"
            graph_request(graph, "post", f"{path}/send", expected=(202,))
            tool._out["sent"] = True
        tool._out["success"] = True
        text = (
            "Microsoft Graph accepted the message for sending."
            if send
            else "Draft created for review."
        )
        text += f"\nDraft ID: {draft_id}"
        if not send and tool._out["web_link"]:
            text += f"\nOpen in Outlook: {tool._out['web_link']}"
    except (requests.exceptions.RequestException, GraphAuthError, MailError, ValueError) as error:
        network_error = isinstance(error, requests.exceptions.RequestException)
        text = f"Network error while {stage}." if network_error else str(error)
        if network_error or (
            isinstance(error, MailError)
            and error.status is not None
            and (error.status == 408 or error.status >= 500)
        ):
            if stage == "sending the draft":
                text += " Sending status is unknown; check Sent Items before retrying."
            elif stage == "creating the draft":
                text += " Creation status is unknown; check Drafts before retrying."
        tool._out["error"] = text
    if not tool._out["success"] and tool._out["draft_id"]:
        text += f"\nDraft ID: {tool._out['draft_id']}."
        if tool._out["web_link"]:
            text += f"\nOpen in Outlook: {tool._out['web_link']}"
    yield tool.create_text_message(text)
    yield tool.create_json_message(dict(tool._out))
