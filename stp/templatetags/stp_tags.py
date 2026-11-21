from django import template

from .. import formatting
from ..utils import to_persian_digits

register = template.Library()


@register.simple_tag(takes_context=True)
def dt(context, value):
    return formatting.fmt_dt(value, context["site"])


@register.simple_tag(takes_context=True)
def date_(context, value):
    return formatting.fmt_date(value, context["site"])


@register.simple_tag(takes_context=True)
def time_(context, value):
    return formatting.fmt_time(value, context["site"])


@register.simple_tag(takes_context=True)
def num(context, value):
    text = "" if value is None else str(value)
    return to_persian_digits(text) if context["site"].language == "fa" else text


@register.filter
def mb(value):
    try:
        return f"{int(value) / 1_048_576:.1f}"
    except (TypeError, ValueError):
        return ""


@register.filter
def get_item(mapping, key):
    return mapping.get(key)
