import httpx
import pytest

from app.core import email

# conftest _send_email ko mock karta hai, isliye asli function pehle save karo
REAL_SEND_EMAIL = email.BrevoEmailService.__dict__["_send_email"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "api_key, code, expected, error_text",
    [
        ("key", 201, "sent", None),
        ("key", 401, "failed", "Brevo 401 - unauthorized: Bad user [email]"),
        (None, 201, "failed", "Email is not configured"),
    ],
)
async def test_custom_message_delivery(
    monkeypatch, api_key, code, expected, error_text
):
    monkeypatch.setattr(email.BrevoEmailService, "_send_email", REAL_SEND_EMAIL)
    monkeypatch.setattr(email.brevo_settings, "BREVO_API_KEY", api_key)
    monkeypatch.setattr(email.brevo_settings, "BREVO_SENDER_EMAIL", "a@example.com")

    async def fake_post(self, url, **kwargs):
        return httpx.Response(
            code,
            json={"code": "unauthorized", "message": "Bad user s@example.com"},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    result = await email.BrevoEmailService.send_custom_message(
        "s@example.com", "Student", "Title", "Body", "Teacher"
    )

    assert result["status"] == expected
    if error_text:
        assert error_text in result["error"]
        assert "s@example.com" not in result["error"]
    else:
        assert result["error"] is None
