from collections.abc import Mapping
from typing import Any

from dify_plugin import ToolProvider
from dify_plugin.entities.oauth import ToolOAuthCredentials
from dify_plugin.errors.tool import ToolProviderOAuthError
from werkzeug import Request

from somark_client import (
    REASON_HINTS,
    TIER_OFFICIAL,
    Endpoint,
    SoMarkError,
    post_once,
    require_credential,
    resolve_endpoint,
)
from somark_login import authorization_url, claim_credentials, refresh_credentials

USAGE_REQUEST_TIMEOUT = 10


class SoMarkProvider(ToolProvider):
    # ---------- Authorize button: sign in to SoMark in the browser and choose a project (see somark_login.py) ----------

    def _oauth_get_authorization_url(self, redirect_uri: str, system_credentials: Mapping[str, Any]) -> str:
        try:
            return authorization_url(redirect_uri, system_credentials)
        except ValueError as e:
            raise ToolProviderOAuthError(str(e)) from e

    def _oauth_get_credentials(
        self, redirect_uri: str, system_credentials: Mapping[str, Any], request: Request
    ) -> ToolOAuthCredentials:
        try:
            credentials, expires_at = claim_credentials(request.args)
        except ValueError as e:
            raise ToolProviderOAuthError(str(e)) from e
        return ToolOAuthCredentials(credentials=credentials, expires_at=expires_at)

    def _oauth_refresh_credentials(
        self, redirect_uri: str, system_credentials: Mapping[str, Any], credentials: Mapping[str, Any]
    ) -> ToolOAuthCredentials:
        try:
            refreshed, expires_at = refresh_credentials(credentials)
        except ValueError as e:
            raise ToolProviderOAuthError(str(e)) from e
        return ToolOAuthCredentials(credentials=refreshed, expires_at=expires_at)

    # ---------- API Key form: SoMark API, OXR Free API or private deployment ----------

    def _validate_credentials(self, credentials: dict[str, Any]) -> None:
        """
        Validate credentials.

        - SoMark API (somark.cn / somark.ai, or any official SoMark address entered as custom):
          https only, API Key required, checked against /usage.
        - OXR Free API: no credential; an API Key entered here is never sent.
        - Private deployment: the address is checked; the key, if any, is checked when parsing.
        """
        endpoint = resolve_endpoint(credentials)  # raises ConfigError (a ValueError)
        require_credential(endpoint)
        if endpoint.tier == TIER_OFFICIAL:
            self._validate_api_key_via_official(endpoint)

    @staticmethod
    def _validate_api_key_via_official(endpoint: Endpoint) -> None:
        try:
            payload = post_once(endpoint, "/usage", timeout=USAGE_REQUEST_TIMEOUT)
        except SoMarkError as e:
            if e.is_auth_error:
                hint = REASON_HINTS.get(e.reason or "") if e.reason != "invalid_token" else None
                raise ValueError(
                    hint or "Invalid API Key, please check and try again / API Key 无效，请检查后重试"
                ) from e
            if e.status is None and e.retryable:
                raise ValueError(f"Failed to connect to SoMark API, please check your network: {e}") from e
            raise ValueError(f"SoMark API Key validation failed: {e}") from e

        data = payload.get("data")
        if (
            isinstance(data, dict)
            and data.get("remaining_paid_pages") == 0
            and data.get("remaining_free_pages_this_month") == 0
        ):
            dashboard = data.get("dashboard_url")
            where = f" Top up at {dashboard}" if isinstance(dashboard, str) and dashboard else ""
            raise ValueError(
                "No remaining page quota on this SoMark account, please check and try again." + where
            )
