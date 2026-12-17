"""
Spell out numbers for engines that read digits literally (Ming-3.0 reads
"2026" as "two zero two six").

Deliberately small: years, ordinals, money, percentages, decimals, plain
integers with thousands separators. Anything it doesn't recognise is left
alone, which is no worse than not normalizing at all.
"""

import re

from num2words import num2words

_CURRENCY = {"$": "dollars", "£": "pounds", "€": "euros"}

_MONEY = re.compile(r"([$£€])(\d[\d,]*)(?:\.(\d{1,2}))?\b")
_PERCENT = re.compile(r"\b(\d+(?:\.\d+)?)\s?%")
_ORDINAL = re.compile(r"\b(\d+)(st|nd|rd|th)\b", re.I)
_YEAR = re.compile(r"\b(1[1-9]\d\d|20\d\d)(s?)\b")
_DECIMAL = re.compile(r"\b(\d+)\.(\d+)\b")
_INTEGER = re.compile(r"\b\d{1,3}(?:,\d{3})+\b|\b\d+\b")


def _int(s: str) -> int:
    return int(s.replace(",", ""))


def _money(m: re.Match) -> str:
    whole = num2words(_int(m.group(2)))
    out = f"{whole} {_CURRENCY[m.group(1)]}"
    if m.group(3):
        out += f" and {num2words(int(m.group(3).ljust(2, '0')))} cents"
    return out


def _year(m: re.Match) -> str:
    words = num2words(int(m.group(1)), to="year")
    if m.group(2):                      # 1990s → nineteen nineties
        words = re.sub(r"y$", "ie", words) + "s"
    return words


def spell_numbers(text: str) -> str:
    if not any(c.isdigit() for c in text):
        return text
    text = _MONEY.sub(_money, text)
    text = _PERCENT.sub(lambda m: f"{num2words(float(m.group(1)) if '.' in m.group(1) else int(m.group(1)))} percent", text)
    text = _ORDINAL.sub(lambda m: num2words(int(m.group(1)), to="ordinal"), text)
    text = _YEAR.sub(_year, text)
    text = _DECIMAL.sub(lambda m: num2words(float(f"{m.group(1)}.{m.group(2)}")), text)
    text = _INTEGER.sub(lambda m: num2words(_int(m.group())), text)
    return text
