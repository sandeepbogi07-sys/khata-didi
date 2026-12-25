"""Webhook signature verification and keyed HMAC sender hashing."""

from __future__ import annotations

import hashlib
import hmac
import re

from app.config import is_missing_or_placeholder

_DIGITS_ONLY_RE = re.compile(r"\D+")


def is_webhook_configured(
    *,
    app_secret: str | None,
    verify_token: str | None,
    hmac_secret: str | None,
) -> bool:
    """Return True only when all required webhook security secrets are set and not placeholders."""
    return not (
        is_missing_or_placeholder(app_secret)
        or is_missing_or_placeholder(verify_token)
        or is_missing_or_placeholder(hmac_secret)
    )


def verify_verify_token(provided_token: str | None, expected_token: str | None) -> bool:
    """Constant-time verification of Meta's hub.verify_token query parameter."""
    if not provided_token or is_missing_or_placeholder(expected_token):
        return False
    assert expected_token is not None
    return hmac.compare_digest(provided_token.strip(), expected_token.strip())


def verify_webhook_signature(
    raw_body: bytes,
    signature_header: str | None,
    app_secret: str | None,
) -> bool:
    """Verify Meta's X-Hub-Signature-256 header against raw request bytes."""
    if is_missing_or_placeholder(app_secret) or not signature_header:
        return False
    if not signature_header.startswith("sha256="):
        return False
    assert app_secret is not None
    provided_digest = signature_header[len("sha256=") :].strip().lower()
    if not provided_digest:
        return False
    expected_digest = hmac.new(
        app_secret.strip().encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(provided_digest, expected_digest)


def hash_sender_id(phone_number: str, hmac_secret: str) -> str:
    """Hash a sender phone number using HMAC-SHA256 so raw numbers are never stored or logged."""
    if is_missing_or_placeholder(hmac_secret):
        raise ValueError("USER_ID_HMAC_SECRET is missing or still a placeholder.")
    normalized = _DIGITS_ONLY_RE.sub("", phone_number.strip())
    if not normalized:
        raise ValueError("Sender identifier must contain digits.")
    digest = hmac.new(
        hmac_secret.strip().encode("utf-8"),
        normalized.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"wa_{digest}"
