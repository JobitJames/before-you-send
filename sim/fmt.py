"""Formatting helpers shared by checks, rules and the UI."""
from __future__ import annotations

import calendar
from decimal import Decimal


def money(x: Decimal | None) -> str:
    if x is None:
        return "unavailable"
    sign = "-" if x < 0 else ""
    return f"{sign}${abs(x):,.2f}"


def signed_money(x: Decimal) -> str:
    return ("+" if x >= 0 else "-") + money(abs(x))


def month(period: str) -> str:
    return calendar.month_name[int(period.split("-")[1])]


def month_end_label(period: str) -> str:
    y, m = map(int, period.split("-"))
    return f"{calendar.month_name[m]} {calendar.monthrange(y, m)[1]}"


def join_words(items: list[str]) -> str:
    items = [i for i in items if i]
    if len(items) <= 1:
        return "".join(items)
    if len(items) == 2:
        return f"{items[0]} and {items[1]}"
    return ", ".join(items[:-1]) + f", and {items[-1]}"


def pct(change: Decimal, base: Decimal) -> str:
    if base == 0:
        return "n/a"
    p = (change / base * 100).quantize(Decimal("0.1"))
    s = f"{p:+}".rstrip("0").rstrip(".") if "." in f"{p}" else f"{p:+}"
    return s + "%"
