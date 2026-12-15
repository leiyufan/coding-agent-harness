"""Demo package used by the s05 examples.

Public helpers live in :mod:`demo_pkg.utils` and are re-exported here so
callers can write ``from demo_pkg import clamp``.
"""

from __future__ import annotations

from .utils import chunk, clamp, slugify

__all__ = ["chunk", "clamp", "slugify"]
__version__ = "0.1.0"
