import ipaddress
from zoneinfo import ZoneInfo

from django.conf import settings

_PERSIAN = "۰۱۲۳۴۵۶۷۸۹"
_ARABIC = "٠١٢٣٤٥٦٧٨٩"
_TO_LATIN = {ord(c): str(i) for i, c in enumerate(_PERSIAN)} | {ord(c): str(i) for i, c in enumerate(_ARABIC)}
_TO_PERSIAN = {ord(str(i)): c for i, c in enumerate(_PERSIAN)}


def to_latin_digits(value: str) -> str:
    return (value or "").translate(_TO_LATIN)


def to_persian_digits(value: str) -> str:
    return (value or "").translate(_TO_PERSIAN)


def get_tz(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo("UTC")


def client_ip(request) -> str:
    """Best-effort client IP. X-Forwarded-For is only honoured when TRUST_PROXY_HEADERS is on."""
    candidate = request.META.get("REMOTE_ADDR", "")
    if settings.TRUST_PROXY_HEADERS:
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
        if forwarded:
            candidate = forwarded.split(",")[0].strip()
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return "unknown"
