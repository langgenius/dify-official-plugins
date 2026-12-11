import secrets
import time
import urllib.parse
from collections.abc import Mapping
from typing import Any

import requests
from werkzeug import Request

from dify_plugin import ToolProvider
from dify_plugin.entities.oauth import ToolOAuthCredentials
from dify_plugin.errors.tool import ToolProviderCredentialValidationError, ToolProviderOAuthError

from tools.feishu_client import FeishuError, auth_mode, tenant_access_token
from tools.user_auth import (
    CALLBACK_PATH,
    UserAuthError,
    authorize_url,
    region_hosts,
    scope,
    token_request,
    userinfo_url,
)


def _oauth_credentials(payload: Mapping[str, Any], region: str, previous_refresh: str | None = None) -> ToolOAuthCredentials:
    access_token = payload.get("access_token")
    if not access_token:
        raise ToolProviderOAuthError("Feishu returned no access token.")
    credentials = {
        "access_token": access_token,
        # Single-use: always keep the newest one.
        "refresh_token": payload.get("refresh_token") or previous_refresh or "",
        "region": region,
    }
    expires_in = int(payload.get("expires_in", 7200))
    return ToolOAuthCredentials(credentials=credentials, expires_at=int(time.time()) + max(expires_in - 120, 0))


class FeishuWorkspaceProvider(ToolProvider):
    # ── credential validation ─────────────────────────────────────────

    def _validate_credentials(self, credentials: dict[str, Any]) -> None:
        mode = auth_mode(credentials)
        try:
            region_hosts(credentials.get("region"))
        except UserAuthError as e:
            raise ToolProviderCredentialValidationError(str(e)) from e
        if mode == "oauth":
            self._validate_user_token(credentials)
            return
        if mode == "per_user":
            self._validate_per_user(credentials)
        try:
            # Proves the App ID and App Secret (and, for app identity, that the app can act at all).
            tenant_access_token(credentials)
        except FeishuError as e:
            raise ToolProviderCredentialValidationError(str(e)) from e

    @staticmethod
    def _validate_user_token(credentials: Mapping[str, Any]) -> None:
        try:
            response = requests.get(
                userinfo_url(credentials.get("region")),
                headers={"Authorization": f"Bearer {credentials['access_token']}"},
                timeout=15,
            )
            payload = response.json()
        except (requests.exceptions.RequestException, ValueError) as e:
            raise ToolProviderCredentialValidationError(f"Could not reach Feishu: {e}") from e
        if payload.get("code") != 0:
            raise ToolProviderCredentialValidationError(f"Invalid or expired Feishu access token: {payload.get('msg')}")

    @staticmethod
    def _validate_per_user(credentials: Mapping[str, Any]) -> None:
        """No user to sign in as yet: check the fields users' sign-ins will depend on."""
        if not (credentials.get("client_id") or "").strip() or not (credentials.get("client_secret") or "").strip():
            raise ToolProviderCredentialValidationError("Each user signs in needs the app's App ID and App Secret.")
        parsed = urllib.parse.urlparse((credentials.get("redirect_uri") or "").strip())
        if parsed.scheme not in ("https", "http") or not parsed.netloc:
            raise ToolProviderCredentialValidationError(
                "Each user signs in needs the Sign-in Callback URL: create the plugin's 'Feishu sign-in' "
                f"endpoint and paste its {CALLBACK_PATH} URL."
            )
        if (parsed.hostname or "").lower() in ("localhost", "127.0.0.1", "::1"):
            raise ToolProviderCredentialValidationError(
                "The Sign-in Callback URL points to localhost, so users' browsers cannot reach it. Replace "
                "'localhost' with your Dify domain (or set ENDPOINT_URL_TEMPLATE so Dify shows the right URL)."
            )
        if not parsed.path.endswith(CALLBACK_PATH):
            raise ToolProviderCredentialValidationError(
                f"The Sign-in Callback URL should be the 'Feishu sign-in' endpoint URL ending in {CALLBACK_PATH}."
            )

    # ── OAuth from the Dify console (one shared account) ──────────────

    def _oauth_get_authorization_url(self, redirect_uri: str, system_credentials: Mapping[str, Any]) -> str:
        params = {
            "client_id": system_credentials["client_id"],
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "scope": scope(system_credentials),
            "state": secrets.token_urlsafe(16),
            "prompt": "consent",
        }
        return f"{authorize_url(system_credentials.get('region'))}?{urllib.parse.urlencode(params)}"

    def _oauth_get_credentials(
        self, redirect_uri: str, system_credentials: Mapping[str, Any], request: Request
    ) -> ToolOAuthCredentials:
        if request.args.get("error"):
            raise ToolProviderOAuthError(f"Feishu sign-in failed: {request.args.get('error')}")
        code = request.args.get("code")
        if not code:
            raise ToolProviderOAuthError("Feishu did not return an authorization code.")
        region = system_credentials.get("region") or "feishu"
        try:
            payload = token_request(
                region,
                {
                    "grant_type": "authorization_code",
                    "client_id": system_credentials["client_id"],
                    "client_secret": system_credentials["client_secret"],
                    "code": code,
                    "redirect_uri": redirect_uri,
                },
            )
        except UserAuthError as e:
            raise ToolProviderOAuthError(str(e)) from e
        return _oauth_credentials(payload, region)

    def _oauth_refresh_credentials(
        self, redirect_uri: str, system_credentials: Mapping[str, Any], credentials: Mapping[str, Any]
    ) -> ToolOAuthCredentials:
        refresh_token = credentials.get("refresh_token")
        if not refresh_token:
            raise ToolProviderOAuthError(
                "No refresh token: enable the offline_access scope for the app and authorize again."
            )
        region = credentials.get("region") or system_credentials.get("region") or "feishu"
        try:
            payload = token_request(
                region,
                {
                    "grant_type": "refresh_token",
                    "client_id": system_credentials["client_id"],
                    "client_secret": system_credentials["client_secret"],
                    "refresh_token": refresh_token,
                },
            )
        except UserAuthError as e:
            raise ToolProviderOAuthError(str(e)) from e
        return _oauth_credentials(payload, region, refresh_token)
