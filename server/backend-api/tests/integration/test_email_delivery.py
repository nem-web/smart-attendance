import httpx
import pytest

from app.core import email
# conftest _send_email ko mock karta hai, isliye asli function pehle save karo
REAL_SEND_EMAIL = email.BrevoEmailService.__dict__["_send_email"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "api_key, code, expected",
    [("key", 201, "sent"), ("key", 401, "failed"), (None, 201, "failed")],
)
async def test_custom_message_delivery(monkeypatch, api_key, code, expected):
    monkeypatch.setattr(email.BrevoEmailService, "_send_email", REAL_SEND_EMAIL)
    monkeypatch.setattr(email.brevo_settings, "BREVO_API_KEY", api_key)
    monkeypatch.setattr(email.brevo_settings, "BREVO_SENDER_EMAIL", "a@example.com")

    async def fake_post(self, url, **kwargs):
        return httpx.Response(
            code,
            json={"code": "unauthorized", "message": "Key not found"},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    result = await email.BrevoEmailService.send_custom_message(
        "s@example.com", "Student", "Title", "Body", "Teacher"
    )

    assert result["status"] == expected