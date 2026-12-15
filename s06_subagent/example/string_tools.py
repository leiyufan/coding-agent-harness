"""Small string helpers used by the s06 subagent examples.

This module is intentionally dependency-free (standard library only) and is
safe to import from other modules or notebooks.
"""

import re
import unicodedata

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def slugify(text: str) -> str:
    """Convert arbitrary text into a lowercase ASCII slug.

    Unicode is normalized to its ASCII approximation, everything is
    lowercased, and any run of non-alphanumeric characters collapses into a
    single hyphen. Leading and trailing hyphens are removed.

    Args:
        text: The string to convert into a slug.

    Returns:
        The slug representation of ``text``.

    Raises:
        TypeError: If ``text`` is not a ``str``.

    Examples:
        >>> slugify("Hello, World!")
        'hello-world'
        >>> slugify("Café naïve")
        'cafe-naive'
        >>> slugify("  Foo__Bar  ")
        'foo-bar'
        >>> slugify("!!!")
        ''
    """
    if not isinstance(text, str):
        raise TypeError(
            f"slugify() expected a str, got {type(text).__name__}"
        )

    ascii_text = (
        unicodedata.normalize("NFKD", text)
        .encode("ascii", errors="ignore")
        .decode("ascii")
    )

    lowered = ascii_text.lower()
    return _NON_ALNUM_RE.sub("-", lowered).strip("-")
