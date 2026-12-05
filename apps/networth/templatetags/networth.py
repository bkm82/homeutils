from decimal import Decimal

from django import template

register = template.Library()


def _format(value, places: int) -> str:
    amount = Decimal(value)
    sign = "-" if amount < 0 else ""
    return f"{sign}${abs(amount):,.{places}f}"


@register.filter
def money(value, places: int = 2) -> str:
    """$1,234.56 (or -$1,234.56). Empty for None."""
    if value is None or value == "":
        return ""
    return _format(value, int(places))


@register.filter
def money_delta(value, places: int = 0) -> str:
    """+$1,234 / -$1,234 for changes; an en dash for no data."""
    if value is None or value == "":
        return "–"
    amount = Decimal(value)
    prefix = "+" if amount > 0 else ""
    return prefix + _format(amount, int(places))


@register.filter
def trend(value) -> str:
    """CSS class for a change: up / down / flat."""
    if value is None or value == "":
        return "flat"
    amount = Decimal(value)
    return "up" if amount > 0 else "down" if amount < 0 else "flat"


@register.filter
def plain_amount(value) -> str:
    """For prefilling inputs: 1234.56, no symbols."""
    if value is None or value == "":
        return ""
    return f"{Decimal(value):.2f}"
