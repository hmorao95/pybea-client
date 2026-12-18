"""
This module runs the command-line interface as ``python -m pybea``.

The ``bea`` console script runs the same :func:`pybea.cli.cli`.
"""

from pybea.cli import cli  # For the console script run by ``python -m``

if __name__ == "__main__":
    cli()
