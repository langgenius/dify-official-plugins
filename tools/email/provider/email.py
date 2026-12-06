import smtplib
import ssl
from typing import Any

from dify_plugin import ToolProvider
from dify_plugin.errors.tool import ToolProviderCredentialValidationError

from tools.send import EMAIL_REGEX, VALID_ENCRYPT_METHODS


class SmtpProvider(ToolProvider):
    def _validate_credentials(self, credentials: dict[str, Any]) -> None:
        """
        Validate SMTP credentials by connecting to the SMTP server and authenticating
        when account/password are provided.
        """
        smtp_server = (credentials.get("smtp_server") or "").strip()
        smtp_port = credentials.get("smtp_port", "")
        email_account = credentials.get("email_account") or ""
        email_password = credentials.get("email_password") or ""
        raw_sender_address = credentials.get("sender_address") or ""
        sender_address = raw_sender_address.strip()
        raw_encrypt_method = credentials.get("encrypt_method", "SSL")
        encrypt_method = raw_encrypt_method.strip().upper() if isinstance(raw_encrypt_method, str) else ""

        if not smtp_server:
            raise ToolProviderCredentialValidationError("SMTP server is required")
        if not smtp_port:
            raise ToolProviderCredentialValidationError("SMTP port is required")
        if encrypt_method not in VALID_ENCRYPT_METHODS:
            raise ToolProviderCredentialValidationError(
                f"Unsupported encrypt method: {raw_encrypt_method!r}. Must be one of: NONE, SSL, TLS"
            )

        has_account = bool(email_account.strip())
        has_password = bool(email_password)
        if has_account != has_password:
            raise ToolProviderCredentialValidationError(
                "Both email account and email password must be provided for SMTP authentication, "
                "or leave both empty for unauthenticated SMTP"
            )

        if raw_sender_address:
            if not EMAIL_REGEX.match(sender_address):
                raise ToolProviderCredentialValidationError(
                    "Invalid sender address: must be a valid mailbox address"
                )
        elif has_account:
            if not EMAIL_REGEX.match(email_account.strip()):
                raise ToolProviderCredentialValidationError(
                    "Invalid email account (not a valid mailbox address); "
                    "configure sender_address to use a non-email SMTP username"
                )
        else:
            raise ToolProviderCredentialValidationError(
                "Sender address is required when email account is not provided"
            )

        try:
            smtp_port = int(smtp_port)
        except (ValueError, TypeError):
            raise ToolProviderCredentialValidationError("SMTP port must be a valid number")

        timeout = 30
        ctx = ssl.create_default_context()
        use_auth = has_account and has_password

        try:
            if encrypt_method == "SSL":
                with smtplib.SMTP_SSL(smtp_server, smtp_port, context=ctx, timeout=timeout) as server:
                    if use_auth:
                        server.login(email_account, email_password)
                    else:
                        code, resp = server.noop()
                        if code != 250:
                            raise ToolProviderCredentialValidationError(
                                f"SMTP server health check failed: {code} {resp}"
                            )
            else:  # NONE or TLS
                with smtplib.SMTP(smtp_server, smtp_port, timeout=timeout) as server:
                    if encrypt_method == "TLS":
                        server.starttls(context=ctx)
                    if use_auth:
                        server.login(email_account, email_password)
                    else:
                        code, resp = server.noop()
                        if code != 250:
                            raise ToolProviderCredentialValidationError(
                                f"SMTP server health check failed: {code} {resp}"
                            )
        except ToolProviderCredentialValidationError:
            raise
        except smtplib.SMTPAuthenticationError as e:
            raise ToolProviderCredentialValidationError(f"Authentication failed: {str(e)}")
        except smtplib.SMTPConnectError as e:
            raise ToolProviderCredentialValidationError(f"Failed to connect to SMTP server: {str(e)}")
        except smtplib.SMTPException as e:
            raise ToolProviderCredentialValidationError(f"SMTP error: {str(e)}")
        except Exception as e:
            raise ToolProviderCredentialValidationError(f"Failed to validate credentials: {str(e)}")
