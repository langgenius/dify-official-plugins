import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from dify_plugin.errors.tool import ToolProviderCredentialValidationError

from provider.email import SmtpProvider
from tools.send import SendEmailToolParameters, send_mail
from tools.send_mail import SendMailTool
from tools.send_mail_batch import SendMailBatchTool


def _make_mock_smtp_context(noop_return=(250, b"OK")):
    server = MagicMock()
    server.noop.return_value = noop_return
    server.sendmail.return_value = {}
    cm = MagicMock()
    cm.__enter__.return_value = server
    cm.__exit__.return_value = False
    return cm, server


class TestSmtpProviderValidation:
    def _provider(self) -> SmtpProvider:
        return SmtpProvider.__new__(SmtpProvider)

    @pytest.mark.parametrize("encrypt_method", ["NONE", "TLS", "SSL"])
    def test_validate_unauthenticated_smtp_skips_login_and_checks_noop(self, encrypt_method):
        cm, server = _make_mock_smtp_context()
        target = "provider.email.smtplib.SMTP_SSL" if encrypt_method == "SSL" else "provider.email.smtplib.SMTP"

        with patch(target, return_value=cm) as mock_cls:
            self._provider()._validate_credentials(
                {
                    "smtp_server": "relay.internal.local",
                    "smtp_port": "25",
                    "email_account": "",
                    "email_password": "",
                    "sender_address": "noreply@internal.local",
                    "encrypt_method": encrypt_method,
                }
            )

        mock_cls.assert_called_once()
        server.login.assert_not_called()
        server.noop.assert_called_once()
        call_names = [c[0] for c in server.method_calls]
        if encrypt_method == "TLS":
            assert call_names == ["starttls", "noop"]
        else:
            assert call_names == ["noop"]

    def test_validate_unauthenticated_noop_failure_raises(self):
        cm, _ = _make_mock_smtp_context(noop_return=(421, b"Service not available"))
        with patch("provider.email.smtplib.SMTP", return_value=cm):
            with pytest.raises(ToolProviderCredentialValidationError, match="health check failed"):
                self._provider()._validate_credentials(
                    {
                        "smtp_server": "relay.internal.local",
                        "smtp_port": "25",
                        "email_account": "",
                        "email_password": "",
                        "sender_address": "noreply@internal.local",
                        "encrypt_method": "NONE",
                    }
                )

    def test_validate_unauthenticated_with_none_values(self):
        cm, server = _make_mock_smtp_context()
        with patch("provider.email.smtplib.SMTP", return_value=cm):
            self._provider()._validate_credentials(
                {
                    "smtp_server": "relay.internal.local",
                    "smtp_port": "25",
                    "email_account": None,
                    "email_password": None,
                    "sender_address": "noreply@internal.local",
                    "encrypt_method": "NONE",
                }
            )
        server.login.assert_not_called()
        server.noop.assert_called_once()

    def test_validate_authenticated_preserves_raw_username_with_separate_sender_address(self):
        cm, server = _make_mock_smtp_context()
        raw_username = " AKIAIOSFODNN7EXAMPLE "
        with patch("provider.email.smtplib.SMTP", return_value=cm):
            self._provider()._validate_credentials(
                {
                    "smtp_server": "email-smtp.us-east-1.amazonaws.com",
                    "smtp_port": "587",
                    "email_account": raw_username,
                    "email_password": "secret",
                    "sender_address": "noreply@example.com",
                    "encrypt_method": "TLS",
                }
            )
        call_names = [c[0] for c in server.method_calls]
        assert call_names == ["starttls", "login"]
        server.login.assert_called_once_with(raw_username, "secret")
        server.noop.assert_not_called()

    def test_validate_unauthenticated_requires_sender_address(self):
        with pytest.raises(ToolProviderCredentialValidationError, match="Sender address is required"):
            self._provider()._validate_credentials(
                {
                    "smtp_server": "relay.internal.local",
                    "smtp_port": "25",
                    "email_account": "",
                    "email_password": "",
                    "encrypt_method": "NONE",
                }
            )

    @pytest.mark.parametrize("bad_sender", ["not-an-email", "   "])
    def test_validate_rejects_invalid_or_whitespace_sender_address(self, bad_sender):
        with pytest.raises(ToolProviderCredentialValidationError, match="Invalid sender address"):
            self._provider()._validate_credentials(
                {
                    "smtp_server": "relay.internal.local",
                    "smtp_port": "25",
                    "email_account": "",
                    "email_password": "",
                    "sender_address": bad_sender,
                    "encrypt_method": "NONE",
                }
            )

    @pytest.mark.parametrize(
        "account,password",
        [
            ("user@example.com", ""),
            ("", "secret"),
            ("   ", "secret"),
        ],
    )
    def test_validate_partial_credentials_rejected(self, account, password):
        with pytest.raises(ToolProviderCredentialValidationError, match="Both email account and email password"):
            self._provider()._validate_credentials(
                {
                    "smtp_server": "smtp.example.com",
                    "smtp_port": "587",
                    "email_account": account,
                    "email_password": password,
                    "sender_address": "noreply@example.com",
                    "encrypt_method": "TLS",
                }
            )

    @pytest.mark.parametrize("bad_method", [None, "", "STARTTLS", "INVALID"])
    def test_validate_rejects_unknown_or_none_encrypt_method(self, bad_method):
        with pytest.raises(ToolProviderCredentialValidationError, match="Unsupported encrypt method"):
            self._provider()._validate_credentials(
                {
                    "smtp_server": "relay.internal.local",
                    "smtp_port": "25",
                    "email_account": "",
                    "email_password": "",
                    "sender_address": "noreply@internal.local",
                    "encrypt_method": bad_method,
                }
            )


    def test_validate_omitted_encrypt_method_defaults_to_ssl(self):
        cm, server = _make_mock_smtp_context()
        with patch("provider.email.smtplib.SMTP_SSL", return_value=cm) as mock_ssl:
            self._provider()._validate_credentials(
                {
                    "smtp_server": "relay.internal.local",
                    "smtp_port": "465",
                    "email_account": "",
                    "email_password": "",
                    "sender_address": "noreply@internal.local",
                }
            )
        mock_ssl.assert_called_once()
        server.login.assert_not_called()
        server.noop.assert_called_once()

    def test_validate_non_email_username_without_sender_address_rejected(self):
        with pytest.raises(ToolProviderCredentialValidationError, match="configure sender_address"):
            self._provider()._validate_credentials(
                {
                    "smtp_server": "email-smtp.us-east-1.amazonaws.com",
                    "smtp_port": "587",
                    "email_account": "ses-smtp-user",
                    "email_password": "secret",
                    "encrypt_method": "TLS",
                }
            )

class TestSendMailFunction:
    @pytest.mark.parametrize("encrypt_method", ["NONE", "TLS", "SSL"])
    def test_send_mail_unauthenticated_transport_and_order(self, encrypt_method):
        cm, server = _make_mock_smtp_context()
        target = "tools.send.smtplib.SMTP_SSL" if encrypt_method == "SSL" else "tools.send.smtplib.SMTP"

        params = SendEmailToolParameters(
            smtp_server="relay.internal.local",
            smtp_port=25,
            sender_address="noreply@internal.local",
            sender_to=["ops@internal.local"],
            subject="Alert",
            email_content="Line 1 alert",
            encrypt_method=encrypt_method,
        )

        with patch(target, return_value=cm):
            result = send_mail(params)

        assert result == {}
        server.login.assert_not_called()
        call_names = [c[0] for c in server.method_calls]
        if encrypt_method == "TLS":
            assert call_names == ["starttls", "sendmail"]
        else:
            assert call_names == ["sendmail"]
        args = server.sendmail.call_args[0]
        assert args[0] == "noreply@internal.local"
        assert args[1] == ["ops@internal.local"]

    def test_send_mail_authenticated_tls_order_and_raw_username(self):
        cm, server = _make_mock_smtp_context()
        raw_username = " ses-smtp-user "

        params = SendEmailToolParameters(
            smtp_server="smtp.example.com",
            smtp_port=587,
            email_account=raw_username,
            email_password="secret",
            sender_address="noreply@example.com",
            sender_to=["dest@example.com"],
            subject="Hello",
            email_content="Body",
            encrypt_method="TLS",
        )

        with patch("tools.send.smtplib.SMTP", return_value=cm):
            result = send_mail(params)

        assert result == {}
        call_names = [c[0] for c in server.method_calls]
        assert call_names == ["starttls", "login", "sendmail"]
        server.login.assert_called_once_with(raw_username, "secret")

    @pytest.mark.parametrize(
        "account,password",
        [
            ("user@example.com", ""),
            ("", "secret"),
            ("   ", "secret"),
        ],
    )
    def test_send_mail_partial_credentials_raises_value_error(self, account, password):
        params = SendEmailToolParameters(
            smtp_server="smtp.example.com",
            smtp_port=587,
            email_account=account,
            email_password=password,
            sender_address="user@example.com",
            sender_to=["dest@example.com"],
            subject="Hello",
            email_content="Body",
            encrypt_method="TLS",
        )
        with pytest.raises(ValueError, match="Both email_account and email_password"):
            send_mail(params)

    @pytest.mark.parametrize("bad_method", ["", "UNKNOWN", "STARTTLS"])
    def test_send_mail_rejects_unknown_encrypt_method(self, bad_method):
        params = SendEmailToolParameters(
            smtp_server="relay.internal.local",
            smtp_port=25,
            sender_address="noreply@internal.local",
            sender_to=["ops@internal.local"],
            subject="Alert",
            email_content="Body",
            encrypt_method=bad_method,
        )
        with pytest.raises(ValueError, match="Unsupported encrypt_method"):
            send_mail(params)


class TestSendMailTools:
    def _make_tool(self, cls, credentials):
        tool = cls.__new__(cls)
        tool.runtime = SimpleNamespace(credentials=credentials)
        tool.create_text_message = lambda text: text
        return tool

    def test_send_mail_tool_unauthenticated_success(self):
        tool = self._make_tool(
            SendMailTool,
            {
                "smtp_server": "relay.internal.local",
                "smtp_port": "25",
                "email_account": "",
                "email_password": "",
                "sender_address": "noreply@internal.local",
                "encrypt_method": "NONE",
            },
        )
        with patch("tools.send_mail.send_mail", return_value={}) as mock_send:
            messages = list(
                tool._invoke(
                    {
                        "send_to": "ops@internal.local",
                        "subject": "Test",
                        "email_content": "Hello",
                    }
                )
            )
        mock_send.assert_called_once()
        sent_params = mock_send.call_args[0][0]
        assert sent_params.email_account == ""
        assert sent_params.email_password == ""
        assert sent_params.sender_address == "noreply@internal.local"
        assert json.loads(messages[0]) == {"ops@internal.local": "send email success"}

    def test_send_mail_tool_authenticated_fallback_sender_address(self):
        tool = self._make_tool(
            SendMailTool,
            {
                "smtp_server": "smtp.example.com",
                "smtp_port": "587",
                "email_account": "user@example.com",
                "email_password": "secret",
                "encrypt_method": "TLS",
            },
        )
        with patch("tools.send_mail.send_mail", return_value={}) as mock_send:
            messages = list(
                tool._invoke(
                    {
                        "send_to": "ops@example.com",
                        "subject": "Test",
                        "email_content": "Hello",
                    }
                )
            )
        mock_send.assert_called_once()
        sent_params = mock_send.call_args[0][0]
        assert sent_params.email_account == "user@example.com"
        assert sent_params.sender_address == "user@example.com"
        assert json.loads(messages[0]) == {"ops@example.com": "send email success"}

    def test_send_mail_tool_preserves_raw_login_with_separate_sender_address(self):
        raw_user = " ses-user-01 "
        tool = self._make_tool(
            SendMailTool,
            {
                "smtp_server": "smtp.example.com",
                "smtp_port": "587",
                "email_account": raw_user,
                "email_password": "secret",
                "sender_address": "noreply@example.com",
                "encrypt_method": "TLS",
            },
        )
        with patch("tools.send_mail.send_mail", return_value={}) as mock_send:
            list(
                tool._invoke(
                    {
                        "send_to": "ops@example.com",
                        "subject": "Test",
                        "email_content": "Hello",
                    }
                )
            )
        sent_params = mock_send.call_args[0][0]
        assert sent_params.email_account == raw_user
        assert sent_params.sender_address == "noreply@example.com"

    @pytest.mark.parametrize("account,password", [("user@example.com", ""), ("", "secret")])
    def test_send_mail_tool_partial_credentials_rejected(self, account, password):
        tool = self._make_tool(
            SendMailTool,
            {
                "smtp_server": "smtp.example.com",
                "smtp_port": "587",
                "email_account": account,
                "email_password": password,
                "sender_address": "noreply@example.com",
                "encrypt_method": "TLS",
            },
        )
        with patch("tools.send_mail.send_mail") as mock_send:
            messages = list(
                tool._invoke(
                    {
                        "send_to": "ops@example.com",
                        "subject": "Test",
                        "email_content": "Hello",
                    }
                )
            )
        mock_send.assert_not_called()
        assert "Both email_account and email_password" in messages[0]

    def test_send_mail_tool_missing_sender_and_account_returns_error(self):
        tool = self._make_tool(
            SendMailTool,
            {
                "smtp_server": "relay.internal.local",
                "smtp_port": "25",
                "email_account": "",
                "email_password": "",
                "sender_address": "",
                "encrypt_method": "NONE",
            },
        )
        with patch("tools.send_mail.send_mail") as mock_send:
            messages = list(
                tool._invoke(
                    {
                        "send_to": "ops@internal.local",
                        "subject": "Test",
                        "email_content": "Hello",
                    }
                )
            )
        mock_send.assert_not_called()
        assert "Sender address is required" in messages[0]

    def test_send_mail_batch_tool_unauthenticated_success(self):
        tool = self._make_tool(
            SendMailBatchTool,
            {
                "smtp_server": "relay.internal.local",
                "smtp_port": "25",
                "email_account": None,
                "email_password": None,
                "sender_address": "noreply@internal.local",
                "encrypt_method": "NONE",
            },
        )
        with patch("tools.send_mail_batch.send_mail", return_value={}) as mock_send:
            messages = list(
                tool._invoke(
                    {
                        "send_to": json.dumps(["a@internal.local", "b@internal.local"]),
                        "subject": "Batch",
                        "email_content": "Hello all",
                    }
                )
            )
        mock_send.assert_called_once()
        assert json.loads(messages[0]) == {
            "a@internal.local": "send email success",
            "b@internal.local": "send email success",
        }

    def test_send_mail_batch_tool_authenticated_fallback_sender_address(self):
        tool = self._make_tool(
            SendMailBatchTool,
            {
                "smtp_server": "smtp.example.com",
                "smtp_port": "587",
                "email_account": "user@example.com",
                "email_password": "secret",
                "encrypt_method": "TLS",
            },
        )
        with patch("tools.send_mail_batch.send_mail", return_value={}) as mock_send:
            messages = list(
                tool._invoke(
                    {
                        "send_to": json.dumps(["a@example.com"]),
                        "subject": "Batch",
                        "email_content": "Hello",
                    }
                )
            )
        mock_send.assert_called_once()
        sent_params = mock_send.call_args[0][0]
        assert sent_params.sender_address == "user@example.com"
        assert json.loads(messages[0]) == {"a@example.com": "send email success"}

    @pytest.mark.parametrize("account,password", [("user@example.com", ""), ("", "secret")])
    def test_send_mail_batch_tool_partial_credentials_rejected(self, account, password):
        tool = self._make_tool(
            SendMailBatchTool,
            {
                "smtp_server": "smtp.example.com",
                "smtp_port": "587",
                "email_account": account,
                "email_password": password,
                "sender_address": "noreply@example.com",
                "encrypt_method": "TLS",
            },
        )
        with patch("tools.send_mail_batch.send_mail") as mock_send:
            messages = list(
                tool._invoke(
                    {
                        "send_to": json.dumps(["a@example.com"]),
                        "subject": "Batch",
                        "email_content": "Hello",
                    }
                )
            )
        mock_send.assert_not_called()
        assert "Both email_account and email_password" in messages[0]

    @pytest.mark.parametrize(
        "tool_cls,patch_target,send_to",
        [
            (SendMailTool, "tools.send_mail.send_mail", "a@internal.local"),
            (SendMailBatchTool, "tools.send_mail_batch.send_mail", json.dumps(["a@internal.local"])),
        ],
    )
    @pytest.mark.parametrize("bad_method", [None, "", "INVALID"])
    def test_both_tools_reject_invalid_or_empty_encrypt_method(self, tool_cls, patch_target, send_to, bad_method):
        tool = self._make_tool(
            tool_cls,
            {
                "smtp_server": "relay.internal.local",
                "smtp_port": "25",
                "email_account": "",
                "email_password": "",
                "sender_address": "noreply@internal.local",
                "encrypt_method": bad_method,
            },
        )
        with patch(patch_target) as mock_send:
            messages = list(
                tool._invoke(
                    {
                        "send_to": send_to,
                        "subject": "Test",
                        "email_content": "Hello",
                    }
                )
            )
        mock_send.assert_not_called()
        assert "Invalid parameter encrypt_method" in messages[0]

    @pytest.mark.parametrize(
        "tool_cls,patch_target,send_to",
        [
            (SendMailTool, "tools.send_mail.send_mail", "a@internal.local"),
            (SendMailBatchTool, "tools.send_mail_batch.send_mail", json.dumps(["a@internal.local"])),
        ],
    )
    def test_both_tools_omitted_encrypt_method_defaults_to_ssl(self, tool_cls, patch_target, send_to):
        tool = self._make_tool(
            tool_cls,
            {
                "smtp_server": "relay.internal.local",
                "smtp_port": "465",
                "email_account": "",
                "email_password": "",
                "sender_address": "noreply@internal.local",
            },
        )
        with patch(patch_target, return_value={}) as mock_send:
            messages = list(
                tool._invoke(
                    {
                        "send_to": send_to,
                        "subject": "Test",
                        "email_content": "Hello",
                    }
                )
            )
        mock_send.assert_called_once()
        assert mock_send.call_args[0][0].encrypt_method == "SSL"
        assert json.loads(messages[0]) == {"a@internal.local": "send email success"}

    @pytest.mark.parametrize(
        "tool_cls,patch_target,send_to",
        [
            (SendMailTool, "tools.send_mail.send_mail", "a@internal.local"),
            (SendMailBatchTool, "tools.send_mail_batch.send_mail", json.dumps(["a@internal.local"])),
        ],
    )
    def test_both_tools_strip_smtp_server_whitespace(self, tool_cls, patch_target, send_to):
        tool = self._make_tool(
            tool_cls,
            {
                "smtp_server": "  relay.example.com  ",
                "smtp_port": "25",
                "email_account": "",
                "email_password": "",
                "sender_address": "noreply@internal.local",
                "encrypt_method": "NONE",
            },
        )
        with patch(patch_target, return_value={}) as mock_send:
            messages = list(
                tool._invoke(
                    {
                        "send_to": send_to,
                        "subject": "Test",
                        "email_content": "Hello",
                    }
                )
            )
        mock_send.assert_called_once()
        assert mock_send.call_args[0][0].smtp_server == "relay.example.com"
        assert json.loads(messages[0]) == {"a@internal.local": "send email success"}
