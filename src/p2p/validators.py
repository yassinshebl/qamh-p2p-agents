"""Normalization and Egyptian IBAN / tax ID validators reused from Sprint 1."""

from __future__ import annotations

import re

# Arabic-Indic (U+0660-U+0669) and Extended Arabic-Indic (U+06F0-U+06F9) digits
_DIGIT_TRANSLATION = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_SAFE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def validate_safe_id(value: str, label: str = "identifier") -> str:
    """Validate that an ID used in file paths contains no path separators or traversal."""
    cleaned = (value or "").strip()
    if not cleaned or ".." in cleaned or not _SAFE_ID_PATTERN.fullmatch(cleaned):
        raise ValueError(f"Unsafe {label}: '{value}'.")
    return cleaned


def to_western_digits(value: str) -> str:
    """Convert Arabic-Indic digits to standard ASCII 0-9 digits."""
    return value.translate(_DIGIT_TRANSLATION)


def is_empty(value: str | None) -> bool:
    """Return True if value is None or blank whitespace."""
    return value is None or (isinstance(value, str) and value.strip() == "")


def normalize_tax_id(value: str | None) -> str | None:
    """Normalize tax ID by converting digits and removing spaces or dashes."""
    if is_empty(value):
        return None
    cleaned = to_western_digits(str(value))
    cleaned = re.sub(r"[\s\-–—]+", "", cleaned)
    return cleaned if cleaned else None


def normalize_iban(value: str | None) -> str | None:
    """Normalize IBAN by converting digits, stripping spaces, and uppercasing."""
    if is_empty(value):
        return None
    cleaned = to_western_digits(str(value))
    cleaned = re.sub(r"\s+", "", cleaned).upper()
    return cleaned if cleaned else None


def check_r2_tax_id(tax_id: str | None) -> list[str]:
    """Validate that a normalized Egyptian tax registration number has 9 ASCII digits."""
    if is_empty(tax_id):
        return ["TAX_ID_INVALID"]
    norm = normalize_tax_id(tax_id)
    if norm is not None and re.fullmatch(r"\d{9}", norm):
        return []
    return ["TAX_ID_INVALID"]


def check_r4_iban(iban: str | None) -> list[str]:
    """Validate an Egyptian IBAN (29 chars: EG + 27 digits) with ISO 13616 mod-97 == 1."""
    if is_empty(iban):
        return ["IBAN_INVALID"]
    norm = normalize_iban(iban)
    if norm is None or len(norm) != 29 or not norm.startswith("EG") or not norm[2:].isdigit():
        return ["IBAN_INVALID"]

    rearranged = norm[4:] + norm[:4]
    numeric_str = rearranged.replace("E", "14").replace("G", "16")
    if int(numeric_str) % 97 != 1:
        return ["IBAN_INVALID"]
    return []
