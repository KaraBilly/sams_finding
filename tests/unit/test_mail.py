"""sams/mail.py：SMTP 邮件发送。"""

import smtplib

import pytest

from sams import mail

SMTP_ENV = {
    "SMTP_HOST": "smtp.example.com",
    "SMTP_PORT": "465",
    "SMTP_SSL": "true",
    "SMTP_USER": "me@example.com",
    "SMTP_PASSWORD": "secret",
    "SMTP_TO": "a@example.com, b@example.com",
}


class FakeSMTP:
    """记录登录与发送；SSL 与 STARTTLS 两种连接各有一个替身。"""

    instances: list["FakeSMTP"] = []

    def __init__(self, host, port, timeout):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.starttls_called = False
        self.login_args = None
        self.messages = []
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def starttls(self):
        self.starttls_called = True

    def login(self, user, password):
        self.login_args = (user, password)

    def send_message(self, message):
        self.messages.append(message)


@pytest.fixture
def smtp_env(monkeypatch):
    for key, value in SMTP_ENV.items():
        monkeypatch.setenv(key, value)


@pytest.fixture
def fake_smtp(monkeypatch):
    FakeSMTP.instances = []
    monkeypatch.setattr(mail.smtplib, "SMTP_SSL", FakeSMTP)
    monkeypatch.setattr(mail.smtplib, "SMTP", FakeSMTP)
    return FakeSMTP.instances


@pytest.mark.parametrize("missing", ["SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "SMTP_TO"])
def test_mail_send_skips_when_unconfigured(monkeypatch, missing):
    for key, value in SMTP_ENV.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv(missing)
    monkeypatch.setattr(mail.smtplib, "SMTP_SSL", lambda *a, **k: pytest.fail("未配置完整时不应连接"))
    monkeypatch.setattr(mail.smtplib, "SMTP", lambda *a, **k: pytest.fail("未配置完整时不应连接"))

    assert mail.mail_send("主题", "正文") is False


def test_mail_send_sends_text_over_ssl(smtp_env, fake_smtp):
    assert mail.mail_send("山姆降价监控", "摘要正文") is True

    (server,) = fake_smtp
    assert (server.host, server.port, server.timeout) == ("smtp.example.com", 465, 30)
    assert server.starttls_called is False
    assert server.login_args == ("me@example.com", "secret")
    (message,) = server.messages
    assert message["Subject"] == "山姆降价监控"
    assert message["From"] == "me@example.com"
    assert message["To"] == "a@example.com, b@example.com"
    assert message.get_content().strip() == "摘要正文"


def test_mail_send_uses_starttls_when_ssl_disabled(monkeypatch, smtp_env, fake_smtp):
    monkeypatch.setenv("SMTP_SSL", "false")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_FROM", "noreply@example.com")

    assert mail.mail_send("主题", "正文") is True

    (server,) = fake_smtp
    assert server.port == 587
    assert server.starttls_called is True
    assert server.messages[0]["From"] == "noreply@example.com"


def test_mail_send_renders_html_body_instead_of_attachment(smtp_env, fake_smtp, tmp_path):
    report = tmp_path / "山姆降价清单_2026-12-11_1648.html"
    report.write_text("<html>清单：瑞士卷</html>", encoding="utf-8")

    assert mail.mail_send("主题", "正文", report) is True

    (message,) = fake_smtp[0].messages
    assert message.get_content_type() == "multipart/alternative"
    assert list(message.iter_attachments()) == []
    plain, html = message.get_payload()
    assert plain.get_content_type() == "text/plain"
    assert plain.get_content().strip() == "正文"
    assert html.get_content_type() == "text/html"
    assert html.get_content_charset() == "utf-8"
    assert html.get_content().strip() == "<html>清单：瑞士卷</html>"


def test_mail_send_returns_false_on_smtp_error(smtp_env, monkeypatch):
    def boom(*args, **kwargs):
        raise smtplib.SMTPAuthenticationError(535, "认证失败")

    monkeypatch.setattr(mail.smtplib, "SMTP_SSL", boom)

    assert mail.mail_send("主题", "正文") is False


def test_mail_send_returns_false_on_invalid_port(monkeypatch, smtp_env, fake_smtp):
    monkeypatch.setenv("SMTP_PORT", "not-a-port")

    assert mail.mail_send("主题", "正文") is False


def test_mail_send_returns_false_when_report_missing(smtp_env, fake_smtp, tmp_path):
    assert mail.mail_send("主题", "正文", tmp_path / "不存在.html") is False
