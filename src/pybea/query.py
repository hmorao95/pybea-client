"""
This module holds the dataset names and query parameters of the BEA Data API (no HTTP).

:data:`DATASETS` lists the datasets the API offers; the helpers spell a
dataset name as the API does and turn keyword parameters into query pairs.
"""

from __future__ import annotations  # For postponed evaluation of annotations

from collections.abc import Iterable  # For recognising several values
from typing import TYPE_CHECKING  # For imports needed only by the type checker

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    from collections.abc import Mapping  # For the parameter mapping type


#: The datasets the API offers (``GetDatasetList`` gives the current list),
#: spelled as the API spells them.
DATASETS = (
    "NIPA",
    "NIUnderlyingDetail",
    "MNE",
    "FixedAssets",
    "ITA",
    "IIP",
    "InputOutput",
    "IntlServTrade",
    "IntlServSTA",
    "GDPbyIndustry",
    "Regional",
    "UnderlyingGDPbyIndustry",
    "APIDatasetMetaData",
)

# Canonical spelling of each dataset, by its lower-case name.
_CANONICAL = {name.lower(): name for name in DATASETS}


# --------------------------------------------------------------------------- #
# Arguments
# --------------------------------------------------------------------------- #
def _dataset(name: str) -> str:
    """
    This function spells a dataset name as the API does (``nipa`` becomes ``NIPA``).

    Unknown names are passed through, so datasets BEA adds later still work.

    Args:
        name (str): The dataset name, any case.

    Returns:
        str: The canonical spelling, or ``name`` stripped.

    Raises:
        ValueError: If the name is empty.
    """
    text = str(name).strip()
    if not text:
        msg = "No dataset given; see BEA().datasets() for the list."
        raise ValueError(msg)
    return _CANONICAL.get(text.lower(), text)


def _param_value(value: object) -> str:
    """
    This function renders one parameter value as BEA expects it.

    Several values (a list, tuple, set, range, generator, NumPy array, pandas
    Series or Index, or the keys of a dict) are joined with commas, as BEA's
    ``MultipleAcceptedFlag`` parameters take them.

    Args:
        value (object): A string, a number or an iterable of them.

    Returns:
        str: The value as text.
    """
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, Iterable) and not isinstance(value, bytes):
        items = sorted(value, key=str) if isinstance(value, (set, frozenset)) else value
        return ",".join(str(v).strip() for v in items)
    return str(value)


def _query(params: Mapping[str, object]) -> list[tuple[str, str]]:
    """
    This function turns keyword parameters into query pairs, leaving out the ``None`` ones.

    Args:
        params (Mapping[str, object]): Parameter name to value.

    Returns:
        list[tuple[str, str]]: The (name, value) pairs.

    Raises:
        ValueError: If a parameter tries to set the key, method or format, or
            is an empty list (or other empty collection).
    """
    reserved = {"userid", "method", "resultformat", "datasetname"}
    pairs: list[tuple[str, str]] = []
    for name, value in params.items():
        if value is None:
            continue
        if name.lower() in reserved:
            msg = f"{name} is set by the client; do not pass it as a parameter."
            raise ValueError(msg)
        text = _param_value(value)
        if not text and not isinstance(value, str):
            msg = (
                f"{name} holds no value. Leave it out, or pass None, for BEA's "
                "default; pass 'ALL' for everything where BEA takes it."
            )
            raise ValueError(msg)
        pairs.append((name, text))
    return pairs
