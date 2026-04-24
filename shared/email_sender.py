"""Reusable Django email helpers for Envirolytics services."""

from __future__ import annotations

from base64 import b64encode
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from html import escape
from pathlib import Path
from typing import Sequence

from django.conf import settings
from django.core.mail import EmailMultiAlternatives


@dataclass(frozen=True, slots=True)
class EmailAttachment:
    """Represents a binary or text email attachment."""

    filename: str
    content: bytes | str
    mimetype: str = "application/octet-stream"


def _normalize_recipients(recipients: str | Sequence[str]) -> list[str]:
    if isinstance(recipients, str):
        recipient_list = [recipients]
    else:
        recipient_list = [email for email in recipients if email]

    if not recipient_list:
        raise ValueError("At least one recipient email is required.")

    return recipient_list


def _format_timestamp(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.strftime("%Y-%m-%d %H:%M:%S %Z").strip()


@lru_cache(maxsize=1)
def _get_logo_data_uri() -> str | None:
    logo_path = Path(__file__).with_name("full_logo.png")
    if not logo_path.exists():
        return None

    logo_bytes = logo_path.read_bytes()
    encoded_logo = b64encode(logo_bytes).decode("ascii")
    return f"data:image/png;base64,{encoded_logo}"


def _build_auth_email_html(
    *,
    greeting: str,
    app_name: str,
    heading: str,
    intro: str,
    highlight_label: str | None = None,
    highlight_value: str | None = None,
    action_label: str | None = None,
    action_url: str | None = None,
    expiry_text: str | None = None,
    warning_text: str,
) -> str:
    escaped_greeting = escape(greeting)
    escaped_app_name = escape(app_name)
    escaped_heading = escape(heading)
    escaped_intro = escape(intro)
    escaped_warning = escape(warning_text)
    escaped_expiry = escape(expiry_text) if expiry_text else ""
    escaped_action_label = escape(action_label) if action_label else ""
    escaped_action_url = escape(action_url, quote=True) if action_url else ""

    highlight_html = ""
    if highlight_value:
        escaped_highlight_label = escape(highlight_label or "Security code")
        escaped_highlight_value = escape(highlight_value).replace(" ", "&nbsp;")
        highlight_html = f"""
            <tr>
              <td style=\"padding: 0 40px 28px;\">
                <div style=\"background: #f1f6f3; border: 1px solid #dbe8e1; border-radius: 12px; padding: 18px 20px; text-align: center;\">
                  <div style=\"font-size: 12px; line-height: 18px; font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase; color: #5c746a; margin-bottom: 10px;\">{escaped_highlight_label}</div>
                  <div style=\"font-size: 32px; line-height: 38px; font-weight: 800; letter-spacing: 0.18em; color: #2d6a4f;\">{escaped_highlight_value}</div>
                </div>
              </td>
            </tr>
        """

    action_html = ""
    if action_label and action_url:
        action_html = f"""
            <tr>
              <td style=\"padding: 0 40px 28px; text-align: center;\">
                <a href=\"{escaped_action_url}\" style=\"display: inline-block; padding: 14px 30px; border-radius: 999px; background: #2d6a4f; color: #ffffff; font-size: 15px; line-height: 20px; font-weight: 700; text-decoration: none;\">{escaped_action_label}</a>
              </td>
            </tr>
        """

    expiry_html = ""
    if expiry_text:
        expiry_html = f"""
            <tr>
              <td style=\"padding: 0 40px 20px;\">
                <p style=\"margin: 0; font-size: 15px; line-height: 24px; color: #33413b;\">{escaped_expiry}</p>
              </td>
            </tr>
        """

    preview_text = escape(f"{app_name} - {heading}")
    logo_data_uri = _get_logo_data_uri()
    logo_html = ""
    if logo_data_uri:
        logo_html = (
            f'<img src="{logo_data_uri}" alt="{escaped_app_name} logo" width="180" '
            'class="email-logo" style="display: inline-block; width: 180px; max-width: 100%; '
            'height: auto; border: 0;">'
        )

    return f"""<!DOCTYPE html>
<html lang=\"en\">
  <head>
    <meta charset=\"utf-8\">
    <meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\">
    <meta name=\"x-apple-disable-message-reformatting\">
    <title>{escaped_app_name}</title>
    <style>
      @media only screen and (max-width: 640px) {{
        .email-shell {{ width: 100% !important; border-radius: 0 !important; }}
        .email-header,
        .email-content,
        .email-footer,
        .email-block {{ padding-left: 24px !important; padding-right: 24px !important; }}
        .email-logo {{ width: 150px !important; }}
        .email-title {{ font-size: 26px !important; line-height: 32px !important; }}
        .email-code {{ font-size: 26px !important; line-height: 32px !important; letter-spacing: 0.12em !important; }}
      }}
    </style>
  </head>
  <body style=\"margin: 0; padding: 0; background-color: #f4f7f6;\">
    <div style=\"display: none; max-height: 0; overflow: hidden; opacity: 0;\">{preview_text}</div>
    <table role=\"presentation\" width=\"100%\" cellspacing=\"0\" cellpadding=\"0\" border=\"0\" style=\"width: 100%; border-collapse: collapse; background-color: #f4f7f6;\">
      <tr>
        <td align=\"center\" style=\"padding: 24px 12px;\">
          <table role=\"presentation\" width=\"100%\" cellspacing=\"0\" cellpadding=\"0\" border=\"0\" class=\"email-shell\" style=\"width: 100%; max-width: 600px; border-collapse: collapse; background-color: #ffffff; border: 1px solid #dfe7e3; border-radius: 16px; overflow: hidden;\">
            <tr>
              <td class=\"email-header\" style=\"padding: 32px 40px; text-align: center; background: linear-gradient(180deg, #f8fff9 0%, #eef6f1 100%);\">
                {logo_html}
              </td>
            </tr>
            <tr>
              <td class=\"email-content\" style=\"padding: 40px 40px 16px;\">
                <p style=\"margin: 0 0 12px; font-size: 18px; line-height: 28px; font-weight: 700; color: #17332b;\">{escaped_greeting}</p>
                <h1 class=\"email-title\" style=\"margin: 0 0 16px; font-size: 30px; line-height: 36px; font-weight: 800; color: #20473a;\">{escaped_heading}</h1>
                <p style=\"margin: 0; font-size: 16px; line-height: 26px; color: #33413b;\">{escaped_intro}</p>
              </td>
            </tr>
            {highlight_html}
            {action_html}
            {expiry_html}
            <tr>
              <td class=\"email-block\" style=\"padding: 0 40px 36px;\">
                <div style=\"border-top: 1px solid #e6ece9; padding-top: 18px; font-size: 13px; line-height: 22px; color: #70807a;\">{escaped_warning}</div>
              </td>
            </tr>
            <tr>
              <td class=\"email-footer\" style=\"padding: 22px 40px 28px; text-align: center; background-color: #fafcfb; font-size: 12px; line-height: 20px; color: #83918b;\">
                &copy; 2026 {escaped_app_name}. All rights reserved.<br>
                Envirolytics Environmental Intelligence Platform
              </td>
            </tr>
          </table>
        </td>
      </tr>
    </table>
  </body>
</html>
"""


def send_email(
    *,
    subject: str,
    body: str,
    recipients: str | Sequence[str],
    html_body: str | None = None,
    attachments: Sequence[EmailAttachment] | None = None,
    from_email: str | None = None,
    reply_to: Sequence[str] | None = None,
    cc: Sequence[str] | None = None,
    bcc: Sequence[str] | None = None,
    fail_silently: bool = False,
) -> int:
    """Send a reusable email with optional HTML and attachments."""

    message = EmailMultiAlternatives(
        subject=subject.strip(),
        body=body,
        from_email=from_email or settings.DEFAULT_FROM_EMAIL,
        to=_normalize_recipients(recipients),
        cc=list(cc or []),
        bcc=list(bcc or []),
        reply_to=list(reply_to or []),
    )

    if html_body:
        message.attach_alternative(html_body, "text/html")

    for attachment in attachments or []:
        message.attach(attachment.filename, attachment.content, attachment.mimetype)

    return message.send(fail_silently=fail_silently)


def send_otp_email(
    *,
    recipient: str,
    otp_code: str,
    expires_in_minutes: int,
    recipient_name: str | None = None,
    app_name: str = "Envirolytics",
    fail_silently: bool = False,
) -> int:
    """Send an OTP email for registration verification."""

    greeting = f"Hello {recipient_name}," if recipient_name else "Hello,"
    subject = f"{app_name} registration verification code"
    body = (
        f"{greeting}\n\n"
        "Use the following one-time password (OTP) to verify your registration:\n\n"
        f"{otp_code}\n\n"
        f"This code expires in {expires_in_minutes} minutes.\n"
        "If you did not request this verification, you can safely ignore this email.\n\n"
        f"{app_name}"
    )
    html_body = _build_auth_email_html(
        greeting=greeting,
        app_name=app_name,
        heading="Verify your email",
        intro=f"We received a request to activate your {app_name} account. Use the one-time password below to complete your registration.",
        highlight_label="Verification code",
        highlight_value=otp_code,
        expiry_text=f"This code expires in {expires_in_minutes} minutes for your security.",
        warning_text="If you did not request this verification, you can safely ignore this email. No changes will be made to your account.",
    )

    return send_email(
        subject=subject,
        body=body,
        recipients=recipient,
        html_body=html_body,
        fail_silently=fail_silently,
    )


def send_password_reset_email(
    *,
    recipient: str,
    reset_url: str | None = None,
    reset_code: str | None = None,
    expires_in_minutes: int | None = None,
    recipient_name: str | None = None,
    app_name: str = "Envirolytics",
    fail_silently: bool = False,
) -> int:
    """Send a password reset email with a link or reset code."""

    if not reset_url and not reset_code:
        raise ValueError("Either reset_url or reset_code must be provided.")

    greeting = f"Hello {recipient_name}," if recipient_name else "Hello,"
    instructions: list[str] = [
        f"{greeting}",
        "",
        "We received a request to reset your password.",
    ]

    if reset_url:
        instructions.extend(["", f"Reset link: {reset_url}"])

    if reset_code:
        instructions.extend(["", f"Reset code: {reset_code}"])

    if expires_in_minutes is not None:
        instructions.extend(["", f"This request expires in {expires_in_minutes} minutes."])

    instructions.extend(
        [
            "",
            "If you did not request a password reset, you can safely ignore this email.",
            "",
            app_name,
        ]
    )

    if reset_url and reset_code:
        intro = (
            f"We received a request to reset your password for your {app_name} account. "
            "Use the secure button or the reset code below to continue."
        )
    elif reset_url:
        intro = f"We received a request to reset your password for your {app_name} account. Use the secure button below to continue."
    else:
        intro = f"We received a request to reset your password for your {app_name} account. Use the reset code below to continue."

    expiry_text = None
    if expires_in_minutes is not None:
        expiry_text = f"This request expires in {expires_in_minutes} minutes for your security."

    html_body = _build_auth_email_html(
        greeting=greeting,
        app_name=app_name,
        heading="Reset your password",
        intro=intro,
        highlight_label="Reset code" if reset_code else None,
        highlight_value=reset_code,
        action_label="Reset Password" if reset_url else None,
        action_url=reset_url,
        expiry_text=expiry_text,
        warning_text="If you did not request this password reset, you can safely ignore this email. No changes will be made to your account.",
    )

    return send_email(
        subject=f"{app_name} password reset instructions",
        body="\n".join(instructions),
        recipients=recipient,
        html_body=html_body,
        fail_silently=fail_silently,
    )


def send_hazard_alert_email(
    *,
    recipients: str | Sequence[str],
    alert_title: str,
    location: str,
    severity: str,
    summary: str,
    recommended_actions: Sequence[str] | None = None,
    alert_url: str | None = None,
    issued_at: datetime | None = None,
    app_name: str = "Envirolytics",
    fail_silently: bool = False,
) -> int:
    """Send a hazard alert email to one or more recipients."""

    body_lines = [
        "Hello,",
        "",
        f"A hazard alert has been issued by {app_name}.",
        "",
        f"Title: {alert_title}",
        f"Location: {location}",
        f"Severity: {severity}",
        f"Summary: {summary}",
    ]

    formatted_timestamp = _format_timestamp(issued_at)
    if formatted_timestamp:
        body_lines.append(f"Issued at: {formatted_timestamp}")

    if recommended_actions:
        body_lines.extend(["", "Recommended actions:"])
        body_lines.extend(f"- {action}" for action in recommended_actions)

    if alert_url:
        body_lines.extend(["", f"More details: {alert_url}"])

    body_lines.extend(["", f"{app_name}"])

    return send_email(
        subject=f"[{severity}] Hazard alert: {alert_title}",
        body="\n".join(body_lines),
        recipients=recipients,
        fail_silently=fail_silently,
    )


def send_agency_report_email(
    *,
    recipients: str | Sequence[str],
    report_title: str,
    report_summary: str,
    attachments: Sequence[EmailAttachment] | None = None,
    agency_name: str | None = None,
    report_period: str | None = None,
    fail_silently: bool = False,
) -> int:
    """Send an agency or compliance report email with attachments."""

    sender_name = agency_name or "Envirolytics"
    body_lines = [
        "Hello,",
        "",
        f"Please find the attached report from {sender_name}.",
        "",
        f"Report: {report_title}",
        f"Summary: {report_summary}",
    ]

    if report_period:
        body_lines.append(f"Reporting period: {report_period}")

    body_lines.extend(["", "Attachments are included with this email.", "", sender_name])

    return send_email(
        subject=f"{sender_name} report: {report_title}",
        body="\n".join(body_lines),
        recipients=recipients,
        attachments=attachments,
        fail_silently=fail_silently,
    )
