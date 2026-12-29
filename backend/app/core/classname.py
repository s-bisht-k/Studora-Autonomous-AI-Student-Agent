"""Class-name parser (E2): "8A", "8-A", "class 8 A", "VIII A" -> (grade, section | None)."""

from __future__ import annotations

import re

_ROMAN = {
    "I": "1", "II": "2", "III": "3", "IV": "4", "V": "5", "VI": "6",
    "VII": "7", "VIII": "8", "IX": "9", "X": "10", "XI": "11", "XII": "12",
}  # fmt: skip
_NAMED = {"NURSERY": "Nursery", "LKG": "LKG", "UKG": "UKG"}
_NOISE = re.compile(r"\b(class|std|standard|grade)\b", re.IGNORECASE)


def parse_class_name(text: str) -> tuple[str, str | None]:
    """Return (grade, section). Grade-only input returns section None (= all sections).

    Raises ValueError for anything that is not a recognisable class.
    """
    cleaned = _NOISE.sub(" ", text.strip())
    cleaned = re.sub(r"[-_/,.]+", " ", cleaned).strip()
    if not cleaned:
        raise ValueError("empty class name")
    upper = cleaned.upper()
    for key, grade in _NAMED.items():
        match = re.fullmatch(rf"{key}(?:\s*([A-Z]))?", upper)
        if match:
            return grade, match.group(1)
    match = re.fullmatch(r"([0-9]{1,2})\s*([A-Z][A-Z0-9]{0,3})?", upper)
    if match:
        grade = str(int(match.group(1)))
        if not 1 <= int(grade) <= 12:
            raise ValueError("grade out of range")
        return grade, match.group(2)
    match = re.fullmatch(r"(XII|XI|X|IX|VIII|VII|VI|IV|V|III|II|I)\s*([A-Z][A-Z0-9]{0,3})?", upper)
    if match:
        return _ROMAN[match.group(1)], match.group(2)
    raise ValueError(f"not a class name: {text!r}")


def display_name(grade: str, section: str) -> str:
    return f"{grade}{section}"
