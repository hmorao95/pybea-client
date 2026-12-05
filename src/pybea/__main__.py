"""
Module entry point enabling ``python -m pybea``.

Running the package as a module delegates to :func:`pybea.core.main`, which
launches the Fire-generated command-line interface, the same as the ``bea``
console script.
"""

from __future__ import annotations

from pybea.core import main

if __name__ == "__main__":
    main()
