from __future__ import annotations

import smtplib
import ssl
import uuid
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from app.core.config import get_settings
from app.core.logging import get_logger

logger = get_logger("email")


class EmailDeliveryError(RuntimeError):
    def __init__(self, message: str, *, uncertain: bool = False) -> None:
        super().__init__(message)
        self.uncertain = uncertain


@dataclass(frozen=True)
class OutboundEmail:
    to_address: str
    subject: str
    text_body: str
    html_body: str | None = None
    attachment_bytes: bytes | None = None
    attachment_filename: str | None = None
    attachment_content_type: str = "application/pdf"
    message_id: str | None = None


def build_message_id(domain: str = "digiroom.local") -> str:
    return make_msgid(idstring=uuid.uuid4().hex, domain=domain)


def estimate_encoded_size(raw_bytes: bytes) -> int:
    # Base64 expands by ~4/3 plus MIME line breaks/headers (~4% overhead)
    return int(len(raw_bytes) * 1.40) + 16_384


def send_email(msg_spec: OutboundEmail) -> str:
    settings = get_settings()
    msg_id = msg_spec.message_id or build_message_id()

    email_msg = EmailMessage()
    email_msg["From"] = settings.smtp_from
    email_msg["To"] = msg_spec.to_address
    email_msg["Subject"] = msg_spec.subject
    email_msg["Date"] = formatdate(localtime=False)
    email_msg["Message-ID"] = msg_id
    email_msg.set_content(msg_spec.text_body)

    if msg_spec.html_body:
        email_msg.add_alternative(msg_spec.html_body, subtype="html")

    if msg_spec.attachment_bytes and msg_spec.attachment_filename:
        maintype, subtype = msg_spec.attachment_content_type.split("/", 1)
        email_msg.add_attachment(
            msg_spec.attachment_bytes,
            maintype=maintype,
            subtype=subtype,
            filename=msg_spec.attachment_filename,
        )

    sent_data_attempted = False
    try:
        if settings.smtp_security == "tls":
            context = ssl.create_default_context()
            with smtplib.SMTP_SSL(
                settings.smtp_host, settings.smtp_port, timeout=20, context=context
            ) as smtp:
                if settings.smtp_username:
                    smtp.login(settings.smtp_username, settings.smtp_password)
                sent_data_attempted = True
                smtp.send_message(email_msg)
        else:
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as smtp:
                if settings.smtp_security == "starttls":
                    context = ssl.create_default_context()
                    smtp.starttls(context=context)
                if settings.smtp_username:
                    smtp.login(settings.smtp_username, settings.smtp_password)
                sent_data_attempted = True
                smtp.send_message(email_msg)
        logger.info(
            "email_accepted",
            extra={"structured": {"action": "smtp_send", "message_id": msg_id}},
        )
        return msg_id
    except (smtplib.SMTPResponseException, smtplib.SMTPRecipientsRefused) as exc:
        raise EmailDeliveryError(f"SMTP rejected message: {exc}", uncertain=False) from exc
    except (TimeoutError, smtplib.SMTPServerDisconnected) as exc:
        # Connection dropped after DATA may have started => uncertain delivery
        raise EmailDeliveryError(
            f"SMTP connection lost during send: {exc}",
            uncertain=sent_data_attempted,
        ) from exc
    except OSError as exc:
        raise EmailDeliveryError(f"SMTP connection failed: {exc}", uncertain=False) from exc


def send_account_email(to_address: str, subject: str, body_text: str) -> str | None:
    """Send account invite/reset/verify emails via configured SMTP.
    In development/test, log a warning if Mailpit isn't running without crashing account creation.
    """
    settings = get_settings()
    try:
        return send_email(
            OutboundEmail(
                to_address=to_address,
                subject=subject,
                text_body=body_text,
            )
        )
    except EmailDeliveryError as exc:
        if settings.app_env in {"development", "test"}:
            logger.warning(
                "account_email_deferred",
                extra={"structured": {"action": "account_email", "error": str(exc)}},
            )
            return None
        raise
