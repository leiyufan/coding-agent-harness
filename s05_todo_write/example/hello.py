#!/usr/bin/env python3
"""Minimal greeting example.

Shows the layout this repo uses for small scripts: type hints on every
function, a docstring explaining behaviour, and a ``main`` guard so the
module can be imported without printing anything.
"""


def greet(name: str) -> None:
    """Print a greeting for ``name``.

    Args:
        name: Who to greet, e.g. ``"Claude"``.
    """
    print(f"Hello, {name}")


def main() -> None:
    """Run the example: greet Claude."""
    greet("Claude")


if __name__ == "__main__":
    main()
