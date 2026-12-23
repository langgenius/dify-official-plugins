import json
from typing import Any, Generator

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin.file.file import File
from tools.markdown_utils import convert_markdown_to_html

from tools.send import EMAIL_REGEX, VALID_ENCRYPT_METHODS, SendEmailToolParameters, send_mail


class SendMailBatchTool(Tool):
    def _invoke(
        self, tool_parameters: dict[str, Any]

    ) -> Generator[ToolInvokeMessage, None, None]:
        """
        invoke tools
        """
        sender = self.runtime.credentials.get("email_account") or ""
        has_account = bool(sender.strip())
        # Use sender_address if provided, otherwise fall back to email_account
        raw_sender_address = self.runtime.credentials.get("sender_address") or ""
        stripped_sender_address = raw_sender_address.strip()
        sender_address = stripped_sender_address or sender.strip()
        email_rgx = EMAIL_REGEX
        password = self.runtime.credentials.get("email_password") or ""
        has_password = bool(password)
        smtp_server = (self.runtime.credentials.get("smtp_server") or "").strip()
        if not smtp_server:
            yield self.create_text_message("please input smtp server")
            return

        smtp_port = self.runtime.credentials.get("smtp_port", "")
        try:
            smtp_port = int(smtp_port)
        except (ValueError, TypeError):
            yield self.create_text_message("Invalid parameter smtp_port(should be int)")
            return
            
        if has_account != has_password:
            yield self.create_text_message(
                "Both email_account and email_password must be provided for SMTP authentication, or leave both empty"
            )
            return

        if raw_sender_address:
            if not email_rgx.match(stripped_sender_address):
                yield self.create_text_message("Invalid parameter sender_address(not a valid mailbox address)")
                return
        elif has_account:
            if not email_rgx.match(sender.strip()):
                yield self.create_text_message("Invalid parameter email_account(not a valid mailbox address) to skip this validation, configure sender_address")
                return
        else:
            yield self.create_text_message("Sender address is required when email account is not provided")
            return

        receivers_email = tool_parameters["send_to"]
        if not receivers_email:
            yield self.create_text_message("please input receiver email")
            return
            
        try:
            receivers_email = json.loads(receivers_email)
        except json.JSONDecodeError:
            yield self.create_text_message("Invalid JSON format for receivers list")
            return

        for receiver in receivers_email:
            if not email_rgx.match(receiver):
                yield self.create_text_message(
                    f"Invalid parameter receiver email, the receiver email({receiver}) is not a mailbox"
                )
                return

        email_content = tool_parameters.get("email_content", "")
        if not email_content:
            yield self.create_text_message("please input email content")
            return

        subject = tool_parameters.get("subject", "")
        if not subject:
            yield self.create_text_message("please input email subject")
            return

        raw_encrypt_method = self.runtime.credentials.get("encrypt_method", "SSL")
        encrypt_method = raw_encrypt_method.strip().upper() if isinstance(raw_encrypt_method, str) else ""
        if encrypt_method not in VALID_ENCRYPT_METHODS:
            yield self.create_text_message(f"Invalid parameter encrypt_method: {raw_encrypt_method}")
            return
            
        # Process CC recipients
        cc_email = tool_parameters.get('cc', '')
        cc_email_list = []
        if cc_email:
            try:
                cc_email_list = json.loads(cc_email)
                for cc_email_item in cc_email_list:
                    if not email_rgx.match(cc_email_item):
                        yield self.create_text_message(
                            f"Invalid parameter cc email, the cc email({cc_email_item}) is not a mailbox"
                        )
                        return
            except json.JSONDecodeError:
                yield self.create_text_message("Invalid JSON format for CC list")
                return
                
        # Process BCC recipients
        bcc_email = tool_parameters.get('bcc', '')
        bcc_email_list = []
        if bcc_email:
            try:
                bcc_email_list = json.loads(bcc_email)
                for bcc_email_item in bcc_email_list:
                    if not email_rgx.match(bcc_email_item):
                        yield self.create_text_message(
                            f"Invalid parameter bcc email, the bcc email({bcc_email_item}) is not a mailbox"
                        )
                        return
            except json.JSONDecodeError:
                yield self.create_text_message("Invalid JSON format for BCC list")
                return
        
        # Check if markdown to HTML conversion is requested
        convert_to_html = tool_parameters.get("convert_to_html", False)
        
        # Store original plain text content before any conversion
        plain_text_content = email_content
        
        if convert_to_html:
            # Convert content to HTML using shared utility
            email_content, plain_text_content = convert_markdown_to_html(email_content)
        
        # Get attachments from parameters (if any)
        attachments = tool_parameters.get("attachments", None)
        
        # Convert single attachment to list if needed
        if attachments is not None and not isinstance(attachments, list):
            attachments = [attachments]
            
        # Get reply-to address
        reply_to = tool_parameters.get("reply_to", None)

        send_email_params = SendEmailToolParameters(
            smtp_server=smtp_server,
            smtp_port=smtp_port,
            email_account=sender,
            email_password=password,
            sender_address=sender_address,
            sender_to=receivers_email,
            subject=subject,
            email_content=email_content,
            plain_text_content=plain_text_content if convert_to_html else None,
            encrypt_method=encrypt_method,
            is_html=convert_to_html,
            attachments=attachments,
            cc_recipients=cc_email_list,
            bcc_recipients=bcc_email_list,
            reply_to_address=reply_to
        )
        
        # Initialize response message for all recipients
        msg = {}
        for receiver in receivers_email + cc_email_list + bcc_email_list:
            msg[receiver] = "send email success"
            
        # Send the email and get result
        result = send_mail(send_email_params)
        
        # Process any error results
        if result:
            for key, (integer_value, bytes_value) in result.items():
                msg[key] = f"send email failed: {integer_value} {bytes_value.decode('utf-8')}"
                
        # Add attachment information to the response
        response_text = json.dumps(msg, indent=2)
        if attachments:
            attachment_info = f"Email sent with {len(attachments)} attachment(s)"
            yield self.create_text_message(f"{attachment_info}. Details: {response_text}")
        else:
            yield self.create_text_message(response_text)
