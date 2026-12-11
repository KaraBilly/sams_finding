"""通知：SMTP 发邮件（摘要正文 + HTML 清单附件）；未配置时跳过。"""

from __future__ import annotations

import os
import smtplib
import sys
from email.message import EmailMessage
from pathlib import Path


def mail_send(subject: str, text: str, attachment: Path | None = None) -> bool:
    """SMTP 已配置则发送邮件，返回是否发送成功；收件人取 SMTP_TO（逗号分隔）。"""
    host = os.getenv("SMTP_HOST", "").strip()
    user = os.getenv("SMTP_USER", "").strip()
    password = os.getenv("SMTP_PASSWORD", "").strip()
    recipients = [addr.strip() for addr in os.getenv("SMTP_TO", "").split(",") if addr.strip()]
    if not (host and user and password and recipients):
        print("ℹ️  邮件未配置，跳过通知")
        return False

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = os.getenv("SMTP_FROM", "").strip() or user
    message["To"] = ", ".join(recipients)
    message.set_content(text)

    try:
        if attachment is not None:
            message.add_attachment(
                Path(attachment).read_text(encoding="utf-8"),
                subtype="html",
                filename=Path(attachment).name,
            )
        port = int(os.getenv("SMTP_PORT", "465"))
        if os.getenv("SMTP_SSL", "true").strip().lower() == "false":
            server = smtplib.SMTP(host, port, timeout=30)
            server.starttls()
        else:
            server = smtplib.SMTP_SSL(host, port, timeout=30)
        with server:
            server.login(user, password)
            server.send_message(message)
    except (smtplib.SMTPException, OSError, ValueError) as exc:
        print(f"⚠️  邮件通知失败：{exc}", file=sys.stderr)
        return False
    return True
