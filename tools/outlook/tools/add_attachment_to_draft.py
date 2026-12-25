from collections.abc import Generator
from typing import Any

import requests
from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage

from tools.graph_client import GraphAuthError, resolve_graph_context
from tools.mail_client import MailError, upload_attachment, validate_attachments
from tools.outputs import with_outputs


class AddAttachmentToDraftTool(Tool):
    @with_outputs
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        self._out.update(attachments=[], count=0)
        try:
            draft_id = tool_parameters.get("draft_id")
            files = tool_parameters.get("file_to_attach")
            name = tool_parameters.get("attachment_name") or ""
            if not isinstance(draft_id, str) or not draft_id.strip():
                raise ValueError("Draft ID is required.")
            if not files:
                raise ValueError("At least one file is required.")
            if not isinstance(name, str):
                raise ValueError("Attachment name must be text.")
            graph = resolve_graph_context(
                self.runtime.credentials, tool_parameters.get("mailbox"), tool=self
            )
            validate_attachments(graph, files)
            for file in files:
                attachment = upload_attachment(graph, draft_id, file, name)
                self._out["attachments"].append(
                    {
                        "id": attachment["id"],
                        "name": attachment.get("name") or "",
                        "size": int(attachment.get("size") or 0),
                    }
                )
                self._out["count"] += 1
                yield self.create_text_message(
                    f"Attachment '{attachment.get('name')}' added to draft successfully!"
                )
                yield self.create_json_message(
                    {
                        "attachment_id": attachment["id"],
                        "name": attachment.get("name"),
                        "content_type": attachment.get("contentType"),
                        "size": attachment.get("size"),
                        "last_modified_datetime": attachment.get("lastModifiedDateTime"),
                        "draft_id": draft_id,
                        "is_inline": attachment.get("isInline", False),
                    }
                )
            self._out["success"] = True
            yield self.create_text_message(
                f"Total {self._out['count']} attachment(s) added successfully."
            )
        except requests.exceptions.RequestException:
            yield self.create_text_message(
                "Attachment request interrupted. Check the draft before retrying."
            )
        except (GraphAuthError, MailError, ValueError) as error:
            yield self.create_text_message(str(error))
