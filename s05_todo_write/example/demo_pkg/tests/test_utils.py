"""Tests for :mod:`demo_pkg.utils`.

The tests use ``unittest.TestCase`` so they run under both the standard
library runner and pytest:

    python -m unittest discover -s s05_todo_write/example/demo_pkg/tests
    python -m pytest s05_todo_write/example/demo_pkg/tests
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

# Make ``import demo_pkg`` work no matter where the runner is invoked from.
PKG_ROOT = Path(__file__).resolve().parents[2]
if str(PKG_ROOT) not in sys.path:
    sys.path.insert(0, str(PKG_ROOT))

import demo_pkg  # noqa: E402
from demo_pkg import clamp, slugify  # noqa: E402
from demo_pkg.utils import chunk  # noqa: E402


class ClampTests(unittest.TestCase):
    """``clamp`` keeps values inside an inclusive range."""

    def test_returns_value_inside_range(self) -> None:
        self.assertEqual(clamp(5, 0, 10), 5)

    def test_clamps_values_outside_range(self) -> None:
        self.assertEqual(clamp(-3, 0, 10), 0)
        self.assertEqual(clamp(42, 0, 10), 10)

    def test_bounds_are_inclusive(self) -> None:
        self.assertEqual(clamp(0, 0, 10), 0)
        self.assertEqual(clamp(10, 0, 10), 10)

    def test_supports_float_bounds(self) -> None:
        self.assertEqual(clamp(1.5, 0.0, 1.0), 1.0)

    def test_rejects_inverted_bounds(self) -> None:
        with self.assertRaises(ValueError):
            clamp(5, 10, 0)


class SlugifyTests(unittest.TestCase):
    """``slugify`` normalises text into a lowercase hyphenated slug."""

    def test_lowercases_and_replaces_punctuation(self) -> None:
        self.assertEqual(slugify("Hello, World!"), "hello-world")

    def test_collapses_separator_runs(self) -> None:
        self.assertEqual(slugify("  --Python  3.13 --"), "python-3-13")

    def test_keeps_alphanumeric_text_unchanged(self) -> None:
        self.assertEqual(slugify("abc123"), "abc123")

    def test_empty_and_separator_only_input(self) -> None:
        self.assertEqual(slugify(""), "")
        self.assertEqual(slugify("-- __ --"), "")


class ChunkTests(unittest.TestCase):
    """``chunk`` splits sequences into fixed-size lists."""

    def test_splits_evenly(self) -> None:
        self.assertEqual(chunk([1, 2, 3, 4], 2), [[1, 2], [3, 4]])

    def test_last_chunk_may_be_shorter(self) -> None:
        self.assertEqual(chunk([1, 2, 3, 4, 5], 2), [[1, 2], [3, 4], [5]])

    def test_size_larger_than_input(self) -> None:
        self.assertEqual(chunk([1, 2], 10), [[1, 2]])

    def test_empty_input_yields_empty_list(self) -> None:
        self.assertEqual(chunk([], 3), [])

    def test_does_not_mutate_input(self) -> None:
        items = [1, 2, 3]
        chunk(items, 2)
        self.assertEqual(items, [1, 2, 3])

    def test_rejects_non_positive_size(self) -> None:
        with self.assertRaises(ValueError):
            chunk([1, 2, 3], 0)
        with self.assertRaises(ValueError):
            chunk([1, 2, 3], -1)


class PackageSurfaceTests(unittest.TestCase):
    """The package re-exports the same helpers as the ``utils`` module."""

    def test_package_reexports_chunk(self) -> None:
        self.assertIs(demo_pkg.chunk, chunk)

    def test_all_names_resolve(self) -> None:
        self.assertEqual(sorted(demo_pkg.__all__), ["chunk", "clamp", "slugify"])
        for name in demo_pkg.__all__:
            with self.subTest(name=name):
                self.assertTrue(callable(getattr(demo_pkg, name)))

    def test_version_is_a_string(self) -> None:
        self.assertIsInstance(demo_pkg.__version__, str)


if __name__ == "__main__":
    unittest.main()
