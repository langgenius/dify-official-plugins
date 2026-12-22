"""
Feishu approval (approval v4) on top of the shared Open Platform client.

Who acts:
- "Each user signs in" / OAuth: the signed-in person. Operations that have a user-token API (my tasks, approve,
  reject, transfer, withdraw, instance detail, my instances) use it. Reading a definition and creating an instance
  only exist for the app token; they are called with the app's token and the signed-in person's own open_id as the
  applicant, so the model cannot act for someone else. They need the App ID / App Secret, which the OAuth
  credential does not carry.
- "App identity": app-token APIs only; the person acted for is given explicitly (open_id), for admins and automations.
"""

import json
from typing import Any, Optional

from tools.feishu_api_utils import PRODUCT, FeishuRequest, _seconds

TOPICS = {"todo": "1", "done": "2", "initiated": "3", "cc_unread": "17", "cc_read": "18"}


class ApprovalClient(FeishuRequest):
    _me: Optional[str] = None

    # ── identity ──────────────────────────────────────────────────────

    @property
    def acts_as_user(self) -> bool:
        return bool(self.user_access_token)

    @property
    def has_app(self) -> bool:
        return bool(self.app_id and self.app_secret)

    def me(self) -> str:
        """The signed-in person's open_id."""
        if self._me is None:
            self._me = self._data("/open-apis/authen/v1/user_info", "get").get("open_id", "")
            if not self._me:
                raise Exception(f"{PRODUCT} did not return the signed-in user's open_id")
        return self._me

    def _person(self, open_id: str, what: str) -> str:
        """Whom an app-token call acts for: the signed-in person, or (app identity) the given open_id."""
        if self.acts_as_user:
            return self.me()
        open_id = (open_id or "").strip()
        if not open_id.startswith("ou_"):
            raise ValueError(f"With the 'App identity' credential, give the open_id (ou_...) of the person to {what}")
        return open_id

    def _need_app(self, what: str) -> None:
        if not self.has_app:
            raise ValueError(
                f"{what} is only available to the app: use the 'Each user signs in' or 'App identity' credential "
                f"(the OAuth credential has no App ID / App Secret)"
            )

    # ── definitions and instances ─────────────────────────────────────

    def get_definition(self, approval_code: str) -> dict:
        self._need_app("Reading an approval definition")
        data = self._send_request(
            f"/open-apis/approval/v4/approvals/{self._q(approval_code)}", "get", params={"locale": "zh-CN"}, as_app=True
        ).get("data") or {}
        form = data.get("form")
        if isinstance(form, str):
            try:
                data["form"] = json.loads(form)
            except ValueError:
                pass
        return data

    def create_instance(self, approval_code: str, form: Any, applicant: str = "", title: str = "") -> dict:
        self._need_app("Creating an approval request")
        if isinstance(form, str):
            try:
                form = json.loads(form or "[]")
            except ValueError as e:
                raise ValueError(f"form must be a JSON list of fields, e.g. [{{\"id\": \"widget1\", \"type\": \"input\", \"value\": \"...\"}}]: {e}") from e
        if not isinstance(form, list):
            raise ValueError("form must be a JSON list of fields")
        body: dict[str, Any] = {"approval_code": approval_code, "open_id": self._person(applicant, "submit for"), "form": json.dumps(form, ensure_ascii=False)}
        if title:
            body["title"] = title
        return self._send_request("/open-apis/approval/v4/instances", payload=body, as_app=True).get("data") or {}

    def get_instance(self, instance_code: str) -> dict:
        if self.has_app:
            data = self._send_request(
                f"/open-apis/approval/v4/instances/{self._q(instance_code)}", "get", params={"user_id_type": "open_id"}, as_app=True
            ).get("data") or {}
        else:
            data = self._data("/open-apis/approval/v4/instances/detail", "get", params={"instance_code": instance_code, "user_id_type": "open_id"})
        if isinstance(data.get("form"), str):
            try:
                data["form"] = json.loads(data["form"])
            except ValueError:
                pass
        return data

    def list_instances(self, approval_code: str, start_time: str, end_time: str, page_size: int = 20, page_token: str = "") -> dict:
        """Mine (user credentials) or all of a definition (app identity), created in the time range."""
        start = _seconds(start_time, name="start_time")
        end = _seconds(end_time, name="end_time")
        if self.acts_as_user:
            params = {"definition_code": approval_code, "start_timestamp": start and start * 1000, "end_timestamp": end and end * 1000, "page_size": page_size, "page_token": page_token, "user_id_type": "open_id"}
            return self._data("/open-apis/approval/v4/instances/initiated", "get", params=params)
        if not approval_code or start is None or end is None:
            raise ValueError("With the 'App identity' credential, give the approval_code and a start and end time")
        params = {"approval_code": approval_code, "start_time": start * 1000, "end_time": end * 1000, "page_size": page_size, "page_token": page_token}
        return self._data("/open-apis/approval/v4/instances", "get", params=params)

    def cancel_instance(self, instance_code: str, approval_code: str = "", applicant: str = "") -> dict:
        if self.acts_as_user:
            return self._send_request("/open-apis/approval/v4/instances/recall", payload={"instance_code": instance_code}, params={"user_id_type": "open_id"})
        body = {"approval_code": approval_code or self.get_instance(instance_code).get("approval_code", ""), "instance_code": instance_code, "user_id": self._person(applicant, "withdraw for")}
        return self._send_request("/open-apis/approval/v4/instances/cancel", payload=body, params={"user_id_type": "open_id"}, as_app=True)

    # ── tasks ─────────────────────────────────────────────────────────

    def list_tasks(self, status: str = "todo", user: str = "", page_size: int = 20, page_token: str = "") -> dict:
        topic = TOPICS.get(status or "todo")
        if topic is None:
            raise ValueError(f"status must be one of {', '.join(TOPICS)}")
        params = {"user_id": self._person(user, "list the tasks of"), "topic": topic, "page_size": page_size, "page_token": page_token, "user_id_type": "open_id"}
        return self._send_request("/open-apis/approval/v4/tasks/query", "get", params=params, as_app=not self.acts_as_user).get("data") or {}

    def _task(self, action: str, instance_code: str, task_id: str, comment: str, user: str, transfer_to: str = "") -> dict:
        user_paths = {"approve": "pass", "reject": "refuse", "transfer": "forward"}
        if self.acts_as_user:
            body: dict[str, Any] = {"instance_code": instance_code, "task_id": task_id, "comment": comment or ""}
            if action == "transfer":
                body["transfer_user_id"] = transfer_to
            return self._send_request(f"/open-apis/approval/v4/tasks/{user_paths[action]}", payload=body, params={"user_id_type": "open_id"})
        body = {
            "approval_code": self.get_instance(instance_code).get("approval_code", ""),
            "instance_code": instance_code,
            "task_id": task_id,
            "user_id": self._person(user, f"{action} for"),
            "comment": comment or "",
        }
        if action == "transfer":
            body["transfer_user_id"] = transfer_to
        return self._send_request(f"/open-apis/approval/v4/tasks/{action}", payload=body, params={"user_id_type": "open_id"}, as_app=True)

    def approve(self, instance_code: str, task_id: str, comment: str = "", user: str = "") -> dict:
        return self._task("approve", instance_code, task_id, comment, user)

    def reject(self, instance_code: str, task_id: str, comment: str = "", user: str = "") -> dict:
        return self._task("reject", instance_code, task_id, comment, user)

    def transfer(self, instance_code: str, task_id: str, transfer_to: str, comment: str = "", user: str = "") -> dict:
        transfer_to = (transfer_to or "").strip()
        if not transfer_to.startswith("ou_"):
            raise ValueError("transfer_to must be the open_id (ou_...) of the new approver")
        return self._task("transfer", instance_code, task_id, comment, user, transfer_to)
