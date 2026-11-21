from datetime import date, datetime

import jdatetime

from .utils import to_persian_digits


def _digits(text: str, site) -> str:
    return to_persian_digits(text) if site.language == "fa" else text


def fmt_date(value, site) -> str:
    if not value:
        return ""
    if isinstance(value, datetime):
        value = value.astimezone(site.tz).date()
    if site.calendar == "jalali":
        text = jdatetime.date.fromgregorian(date=value).strftime("%Y/%m/%d")
    else:
        text = value.isoformat()
    return _digits(text, site)


def fmt_time(value, site) -> str:
    if not value:
        return ""
    if isinstance(value, datetime):
        value = value.astimezone(site.tz)
    return _digits(value.strftime("%H:%M"), site)


def fmt_dt(value, site) -> str:
    if not value:
        return ""
    local = value.astimezone(site.tz)
    return f"{fmt_date(local, site)} {fmt_time(local, site)}"
