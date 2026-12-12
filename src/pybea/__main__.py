"""
Run the command-line interface as ``python -m pybea``.

The ``bea`` console script runs the same :func:`pybea.cli.cli`.
"""

from pybea.cli import cli

if __name__ == "__main__":
    cli()
