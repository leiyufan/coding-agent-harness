"""Reusable, dependency-free helpers for the ``demo_pkg`` example package.

Every helper here is a pure function that only touches the standard library,
which keeps the package importable in the course examples without any extra
setup.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TypeVar

T = TypeVar("T")

__all__ = ["chunk", "clamp", "slugify"]


def clamp(value: float, low: float, high: float) -> float:
    """Constrain ``value`` to the inclusive range ``[low, high]``.

    Args:
        value: Number to constrain.
        low: Lower bound, returned when ``value`` is below it.
        high: Upper bound, returned when ``value`` is above it.

    Returns:
        ``low`` if ``value < low``, ``high`` if ``value > high``, otherwise
        ``value`` unchanged.

    Raises:
        ValueError: If ``low`` is greater than ``high``.
    """
    if low > high:
        raise ValueError(f"low ({low}) must not exceed high ({high})")
    if value < low:
        return low
    if value > high:
        return high
    return value


def slugify(text: str) -> str:
    """Convert free-form ``text`` into a lowercase hyphenated slug.

    Every character that is not an ASCII letter or digit becomes a separator,
    runs of separators collapse into a single ``"-"``, and leading/trailing
    separators are dropped.

    Args:
        text: Arbitrary text, e.g. ``"Hello, World!"``.

    Returns:
        The slug, e.g. ``"hello-world"``. An empty or separator-only input
        yields ``""``.
    """
    hyphenated = "".join(
        char if char.isascii() and char.isalnum() else "-"
        for char in text.lower()
    )
    return "-".join(part for part in hyphenated.split("-") if part)


def chunk(items: Sequence[T], size: int) -> list[list[T]]:
    """Split ``items`` into consecutive lists of at most ``size`` elements.

    Args:
        items: Sequence to split; it is never mutated.
        size: Maximum number of elements per chunk.

    Returns:
        A list of lists. The final chunk may be shorter, and an empty
        ``items`` yields an empty list.

    Raises:
        ValueError: If ``size`` is not positive.
    """
    if size <= 0:
        raise ValueError(f"size must be positive, got {size}")
    starts = range(0, len(items), size)
    # PEP 8: spaces around ':' when the slice operands are expressions.
    return [list(items[start : start + size]) for start in starts]
