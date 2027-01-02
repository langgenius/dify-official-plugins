from typing import Any, Generator

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from feishu_api_utils import SignInAware, FeishuRequest


class CreateTaskTool(SignInAware, Tool):
    def _invoke(
        self, tool_parameters: dict[str, Any]
    ) -> Generator[ToolInvokeMessage, None, None]:
        tasklist_guid = (tool_parameters.get("tasklist_guid") or "").strip()
        section_guid = (tool_parameters.get("section_guid") or "").strip()
        if section_guid and not tasklist_guid:
            raise ValueError("section_guid requires tasklist_guid from the same tasklist")

        tasklist = {"tasklist_guid": tasklist_guid} if tasklist_guid else None
        if tasklist and section_guid:
            tasklist["section_guid"] = section_guid

        client = FeishuRequest.for_tool(self)
        summary = tool_parameters.get("summary")
        start_time = tool_parameters.get("start_time")
        end_time = tool_parameters.get("end_time")
        completed_time = tool_parameters.get("completed_time")
        description = tool_parameters.get("description")
        res = client.create_task(
            summary, start_time, end_time, completed_time, description, tasklist=tasklist
        )
        yield self.create_json_message(res)
