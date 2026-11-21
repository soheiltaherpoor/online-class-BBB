"""Secret handling: Fernet for the stored BBB secret, HMAC for instructor access codes."""
import base64
import hashlib
import hmac
import os
import secrets

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings

_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I


def _fernet() -> Fernet:
    explicit = os.environ.get("FIELD_ENCRYPTION_KEY")
    if explicit:
        return Fernet(explicit.encode())
    digest = hashlib.sha256(("stp-fernet:" + settings.SECRET_KEY).encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt(plain: str) -> str:
    return _fernet().encrypt(plain.encode()).decode() if plain else ""


def decrypt(token: str) -> str:
    if not token:
        return ""
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        return ""


def normalize_code(code: str) -> str:
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


def hash_code(code: str) -> str:
    return hmac.new(
        ("stp-code:" + settings.SECRET_KEY).encode(), normalize_code(code).encode(), hashlib.sha256
    ).hexdigest()


def generate_code() -> str:
    raw = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(16))
    return "-".join(raw[i : i + 4] for i in range(0, 16, 4))
