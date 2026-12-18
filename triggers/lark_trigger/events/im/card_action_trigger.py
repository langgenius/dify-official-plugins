from typing import Any, Mapping

import lark_oapi as lark
from lark_oapi.event.callback.model.p2_card_action_trigger import (
    P2CardActionTrigger,
    P2CardActionTriggerResponse,
)
from werkzeug import Request

from dify_plugin.entities.trigger import Variables
from dify_plugin.interfaces.trigger import Event
from .._shared import build_raw_request


class CardActionTriggerEvent(Event):
    def _on_event(
        self,
        request: Request,
        parameters: Mapping[str, Any],
        payload: Mapping[str, Any],
    ) -> Variables:
        """
        Handle Lark Interactive Card callback event (card.action.trigger).
        """
        captured: dict[str, P2CardActionTrigger] = {}

        def _capture(data: P2CardActionTrigger) -> P2CardActionTriggerResponse:
            captured["payload"] = data
            return P2CardActionTriggerResponse({})

        encrypt_key = self.runtime.subscription.properties.get("lark_encrypt_key") or ""
        verification_token = self.runtime.subscription.properties.get("lark_verification_token") or ""

        handler = (
            lark.EventDispatcherHandler.builder(encrypt_key, verification_token)
            .register_p2_card_action_trigger(_capture)
            .build()
        )
        handler.do(build_raw_request(request))

        callback = captured.get("payload")
        if callback is None or callback.event is None:
            raise ValueError("card.action.trigger event is None")

        ev = callback.event

        operator_obj = ev.operator
        operator = {
            "open_id": (operator_obj.open_id or "") if operator_obj else "",
            "user_id": (operator_obj.user_id or "") if operator_obj else "",
            "union_id": (operator_obj.union_id or "") if operator_obj else "",
            "tenant_key": (operator_obj.tenant_key or "") if operator_obj else "",
        }

        ctx_obj = ev.context
        context = {
            "url": (ctx_obj.url or "") if ctx_obj else "",
            "preview_token": (ctx_obj.preview_token or "") if ctx_obj else "",
            "open_message_id": (ctx_obj.open_message_id or "") if ctx_obj else "",
            "open_chat_id": (ctx_obj.open_chat_id or "") if ctx_obj else "",
        }

        act_obj = ev.action
        raw_value = act_obj.value if (act_obj and isinstance(act_obj.value, dict)) else {}
        raw_form_value = act_obj.form_value if (act_obj and isinstance(act_obj.form_value, dict)) else {}
        action = {
            "tag": (act_obj.tag or "") if act_obj else "",
            "name": (act_obj.name or "") if act_obj else "",
            "value": raw_value,
            "option": (act_obj.option or "") if act_obj else "",
            "options": list(act_obj.options) if (act_obj and act_obj.options) else [],
            "input_value": (act_obj.input_value or "") if act_obj else "",
            "form_value": raw_form_value,
            "checked": bool(act_obj.checked) if (act_obj and act_obj.checked is not None) else False,
            "timezone": (act_obj.timezone or "") if act_obj else "",
        }

        variables_dict: dict[str, Any] = {
            "operator": operator,
            "operator_open_id": operator["open_id"],
            "token": ev.token or "",
            "open_chat_id": context["open_chat_id"],
            "open_message_id": context["open_message_id"],
            "context": context,
            "action": action,
            "form_value": raw_form_value,
        }

        return Variables(variables=variables_dict)
