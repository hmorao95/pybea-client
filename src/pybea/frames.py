"""
This module turns BEA's data rows into DataFrames (no HTTP).

Values arrive as text formatted with commas, and suppressed or missing cells
carry markers such as ``(D)`` or ``(NA)``, in the value or (then with the value
``0``) in the note reference: they become NaN, with the marker kept in a
``flag`` column. Period labels (``2024``, ``2024Q3``, ``2024M07``)
become dates, and the opt-in tidy shape puts the series code into
``variable`` and the number into ``value``.
"""

from __future__ import annotations  # For postponed evaluation of annotations

import re  # For recognising period labels and quarter codes
from itertools import starmap  # For building the period labels
from typing import TYPE_CHECKING, Any  # For type hints

import pandas as pd  # For building and reshaping the DataFrames

# Shared plumbing of the wrappers (logging, throttle, retries, CLI, frames).
from wrapkit.frames import as_polars as _to_polars  # For the polars conversion
from wrapkit.frames import (
    empty_tidy,  # For the empty tidy frame
    period_start,  # For the period start dates
    snake,  # For snake-case dimension names
    tidy_frame,  # For the shared tidy shape
)

from pybea.parsing import _records  # For the data records of an answer

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    from collections.abc import Iterable, Mapping, Sequence  # For argument types

    # polars is an optional extra, imported lazily at runtime (as_polars).
    import polars as pl  # For the polars return type


# Columns of a GetData row that are not dimensions of the tidy shape.
_VALUE = "DataValue"
# MNE rows repeat the value without thousands separators and carry the cell's
# place in BEA's table; none of the three identifies a row.
_UNFORMATTED = "DataValueUnformatted"
_LAYOUT = ("TableColumnDisplayOrder", "TableRowDisplayOrder")
# The place of a series in a national accounts or fixed assets table; it moves
# when BEA adds a line.
_LINE = "LineNumber"
# Parameters of an MNE request that change what its rows mean and that the rows
# do not repeat: the same series, row and column codes stand for inward and
# outward investment, or for majority-owned and all affiliates.
_SELECTION = (
    "DirectionOfInvestment",
    "Classification",
    "OwnershipLevel",
    "NonbankAffiliatesOnly",
)
_UNIT = "CL_UNIT"
_UNIT_MULT = "UNIT_MULT"
_NOTE = "NoteRef"
_PERIOD = "TimePeriod"
_NOT_DIMENSIONS = frozenset(
    {
        _VALUE,
        _UNFORMATTED,
        *_LAYOUT,
        _UNIT,
        _UNIT_MULT,
        _NOTE,
        _PERIOD,
        "Year",
        "Quarter",
    }
)

# The column that names the series in each dataset's rows, in order of
# preference; it becomes the ``variable`` of the tidy shape.
_VARIABLE_COLUMNS = ("SeriesCode", "TimeSeriesId", "Code", "SeriesID", "TableID")

# Dimension names that wrapkit's snake_case would spell badly.
_RENAMES = {"IndustrYDescription": "industry_description"}

# Label columns: compared as values, not used as keys, by the incremental
# helpers (BEA rewords them now and then). TableName holds a code: a series can
# stand on the same line of two tables.
_LABEL = re.compile(r"(description|(?<!table)(?<!table_)name)$", re.IGNORECASE)

# The extra columns of the tidy shape, after ``unit``.
_TIDY_EXTRAS = ("unit_mult", "flag", "note_ref")

# The marker of a small amount: the 0 BEA sends with it is rounded, not hidden.
_SMALL = "(L)"
# A marker among a row's note references: ``(D)``, or ``2 (NA)`` next to a
# footnote. ``(L)`` is looked for only where no other marker stands.
_MARKER = re.compile(r"(\((?!L\))[A-Z]+\))")
_SMALL_MARKER = re.compile(r"(\(L\))")

# Quarter codes of GDPbyIndustry rows (``I`` to ``IV``, or ``1`` to ``4``).
_QUARTERS = {"I": 1, "II": 2, "III": 3, "IV": 4, "1": 1, "2": 2, "3": 3, "4": 4}

# The frequency of a period label: 2024, 2024Q3, 2024M07.
_FREQUENCY_OF = (
    (re.compile(r"^\d{4}$"), "A"),
    (re.compile(r"^\d{4}Q[1-4]$", re.IGNORECASE), "Q"),
    (re.compile(r"^\d{4}M\d{1,2}$", re.IGNORECASE), "M"),
)


def _numbers(values: pd.Series) -> tuple[pd.Series, pd.Series]:
    """
    This function parses BEA's value text into numbers, keeping the markers.

    Commas are thousands separators (``"1,234.5"``). Markers such as
    ``(D)`` (suppressed), ``(NA)`` (not available), ``(NM)`` or ``...``
    become NaN, and the marker goes into the flag; a blank value is NaN with
    no flag.

    Args:
        values (pd.Series): The ``DataValue`` column.

    Returns:
        tuple[pd.Series, pd.Series]: The numbers (float64) and the flags
        (string, ``<NA>`` where the value is a number or blank).
    """
    text = values.astype("string").str.strip()
    numbers = pd.to_numeric(text.str.replace(",", "", regex=False), errors="coerce")
    numbers = numbers.astype("float64")
    marker = numbers.isna() & text.notna() & text.ne("")
    flags = text.where(marker.fillna(value=False).astype(bool))
    return numbers, flags


def _withheld(numbers: pd.Series, flags: pd.Series, notes: pd.Series) -> pd.Series:
    """
    This function finds the cells whose marker stands only in the note reference.

    The regional tables send a cell that is suppressed or not available as
    the value ``0`` with the marker in ``NoteRef``. Only a 0 or a blank value
    counts as such a cell, and a 0 marked ``(L)`` alone (a small amount) is a
    number. Footnote numbers, ``2`` or ``(2)``, are no markers. ``(D)`` and
    ``(NA)`` have been seen in BEA's answers; any other capital letters in
    brackets, such as ``(NM)``, are read the same way.

    Args:
        numbers (pd.Series): The parsed values.
        flags (pd.Series): Their flags; a flagged cell is left out.
        notes (pd.Series): The ``NoteRef`` column.

    Returns:
        pd.Series: The marker of each such cell (string), ``<NA>`` elsewhere.
    """
    text = notes.astype("string")
    markers = text.str.extract(_MARKER, expand=False)
    markers = markers.fillna(text.str.extract(_SMALL_MARKER, expand=False))
    small = markers.eq(_SMALL).fillna(value=False).astype(bool)
    shown = numbers.notna() & (numbers.ne(0) | small)
    return markers.mask(shown | flags.notna())


def _period_label(row_year: object, quarter: object) -> str:
    """
    This function builds a period label from GDPbyIndustry's ``Year`` and ``Quarter``.

    Annual rows repeat the year (or leave the quarter blank); quarterly rows
    carry ``I`` to ``IV`` (or ``1`` to ``4``).

    Args:
        row_year (object): The ``Year`` cell.
        quarter (object): The ``Quarter`` cell.

    Returns:
        str: ``2024`` or ``2024Q3``.
    """
    year = str(row_year).strip()
    number = _QUARTERS.get(str(quarter).strip().upper())
    return f"{year}Q{number}" if number else year


def _labels(frame: pd.DataFrame) -> pd.Series:
    """
    This function returns the period label of each row.

    Args:
        frame (pd.DataFrame): The raw rows.

    Returns:
        pd.Series: ``TimePeriod``, or a label built from ``Year`` and
        ``Quarter``, or ``Year``; missing when none is there.
    """
    if _PERIOD in frame.columns:
        return frame[_PERIOD].astype("string").str.strip()
    if "Year" in frame.columns and "Quarter" in frame.columns:
        built = list(
            starmap(_period_label, zip(frame["Year"], frame["Quarter"], strict=True))
        )
        return pd.Series(built, index=frame.index, dtype="string")
    if "Year" in frame.columns:
        return frame["Year"].astype("string").str.strip()
    return pd.Series(pd.NA, index=frame.index, dtype="string")


def _start(label: str) -> pd.Timestamp | None:
    """
    This function returns the start of one period label, or ``None`` when it cannot be read.

    Args:
        label (str): The label.

    Returns:
        pd.Timestamp | None: The first day of the period, or ``None``.
    """
    try:
        return period_start(label)
    except ValueError:
        return None


def _dates(labels: pd.Series) -> pd.Series:
    """
    This function parses period labels (``2024``, ``2024Q3``, ``2024M07``) into start dates.

    Args:
        labels (pd.Series): The labels.

    Returns:
        pd.Series: The first day of each period (``datetime64[ns]``), NaT
        where a label cannot be read.
    """
    parsed = {str(label): _start(str(label)) for label in labels.dropna().unique()}
    return pd.to_datetime(labels.map(parsed)).astype("datetime64[ns]")


def _frequency(label: object) -> str | None:
    """
    This function tells the frequency of a period label.

    Args:
        label (object): ``2024``, ``2024Q3``, ``2024M07`` or anything else.

    Returns:
        str | None: ``A``, ``Q`` or ``M``, or ``None`` for another label.
    """
    text = str(label).strip()
    for pattern, code in _FREQUENCY_OF:
        if pattern.match(text):
            return code
    return None


def _data_frame(results: Sequence[Mapping[str, Any]]) -> pd.DataFrame:
    """
    This function builds the default-shape frame of a GetData answer.

    BEA's columns are kept as they come. A parsed ``date`` goes first,
    ``DataValue`` becomes float64 (markers in a ``flag`` column right after
    it) and ``UNIT_MULT`` an integer. ``NoteRef`` is always there, since BEA
    leaves it out of an answer in which no row has a note. The footnotes go into
    ``frame.attrs["notes"]``, a mapping of ``NoteRef`` to text.

    Args:
        results (Sequence[Mapping[str, Any]]): The ``Results`` objects.

    Returns:
        pd.DataFrame: One row per data cell.
    """
    rows = [row for result in results for row in _records(result.get("Data"))]
    notes = {
        str(note.get(_NOTE, "")).strip(): str(note.get("NoteText", "")).strip()
        for result in results
        for note in _records(result.get("Notes"))
    }
    frame = pd.DataFrame(rows)
    if frame.empty:
        frame = pd.DataFrame({"date": pd.Series(dtype="datetime64[ns]")})
        frame.attrs["notes"] = notes
        return frame
    frame.insert(0, "date", _dates(_labels(frame)))
    if _NOTE not in frame.columns:
        frame[_NOTE] = pd.Series(pd.NA, index=frame.index, dtype="string")
    if _VALUE in frame.columns:
        numbers, flags = _numbers(frame[_VALUE])
        markers = _withheld(numbers, flags, frame[_NOTE])
        frame[_VALUE] = numbers.mask(markers.notna())
        flags = flags.fillna(markers)
        frame.insert(list(frame.columns).index(_VALUE) + 1, "flag", flags)
    if _UNIT_MULT in frame.columns:
        frame[_UNIT_MULT] = pd.to_numeric(frame[_UNIT_MULT], errors="coerce").astype(
            "Int64"
        )
    frame.attrs["notes"] = notes
    return frame


def _add_selection(frame: pd.DataFrame, pairs: Iterable[tuple[str, str]]) -> None:
    """
    This function adds to MNE rows the parameters that tell two selections apart.

    The columns take the names BEA gives the parameters and hold the values
    asked for, in lower case, as BEA reads them in any case; a parameter that
    was not given is missing.

    Args:
        frame (pd.DataFrame): The default-shape frame, changed in place; an
            empty one is left alone.
        pairs (Iterable[tuple[str, str]]): The request's parameters.
    """
    if frame.empty:
        return
    asked = {name.lower(): value.lower() for name, value in pairs}
    for col in _SELECTION:
        if col not in frame.columns:
            frame[col] = pd.Series(
                asked.get(col.lower()), index=frame.index, dtype="string"
            )


def _variable_column(frame: pd.DataFrame) -> str | None:
    """
    This function picks the column that names the series.

    Args:
        frame (pd.DataFrame): A default-shape frame.

    Returns:
        str | None: ``SeriesCode`` (NIPA), ``TimeSeriesId`` (ITA, IIP,
        services trade), ``Code`` (Regional), ``SeriesID`` (MNE),
        ``TableID`` (GDP by industry), or ``None``.
    """
    return next((c for c in _VARIABLE_COLUMNS if c in frame.columns), None)


def _dimension_map(frame: pd.DataFrame, variable: str | None) -> dict[str, str]:
    """
    This function maps a default-shape frame's descriptive columns to tidy dimension names.

    Args:
        frame (pd.DataFrame): A default-shape frame.
        variable (str | None): The column that becomes ``variable``.

    Returns:
        dict[str, str]: Raw column name to snake_case dimension name.
    """
    skip = {*_NOT_DIMENSIONS, "date", "flag", variable}
    return {
        col: _RENAMES.get(col, snake(col))
        for col in map(str, frame.columns)
        if col not in skip
    }


def _to_tidy(frame: pd.DataFrame, dataset: str) -> pd.DataFrame:
    """
    This function reshapes a default-shape frame into the shared tidy shape.

    The descriptive columns become snake_case dimensions; a ``frequency``
    dimension is added from the period label when BEA sends none (NIPA mixes
    annual, quarterly and monthly rows of one series). The series code goes
    into ``variable``, the number into ``value``, ``CL_UNIT`` into ``unit``.
    After ``unit`` come ``unit_mult`` (BEA's ``UNIT_MULT``, not applied),
    ``flag`` and ``note_ref``, then, for MNE, ``data_value_unformatted`` and
    the two display orders.

    Args:
        frame (pd.DataFrame): The default-shape frame.
        dataset (str): The dataset, the ``variable`` when no column names the
            series.

    Returns:
        pd.DataFrame: Columns ``date``, the dimensions, ``variable``,
        ``value``, ``unit``, ``unit_mult``, ``flag``, ``note_ref`` and MNE's
        extra columns, sorted by the dimensions, then ``date``.
    """
    variable = _variable_column(frame)
    dims = _dimension_map(frame, variable)
    part = frame[list(dims)].rename(columns=dims)
    if "frequency" not in part.columns:
        part["frequency"] = _labels(frame).map(_frequency)
    dim_cols = [*part.columns, "variable"]
    if frame.empty or _VALUE not in frame.columns:
        empty = empty_tidy(dim_cols)
        for col in _TIDY_EXTRAS:
            empty[col] = pd.Series(dtype="Int64" if col == "unit_mult" else "string")
        return empty
    part.insert(0, "date", frame["date"])
    part["variable"] = frame[variable] if variable else dataset
    part["value"] = frame[_VALUE]
    part["unit"] = frame[_UNIT] if _UNIT in frame.columns else None
    extras = {
        "unit_mult": frame[_UNIT_MULT] if _UNIT_MULT in frame.columns else None,
        "flag": frame["flag"],
        "note_ref": frame[_NOTE],
    }
    mne = {snake(c): frame[c] for c in (_UNFORMATTED, *_LAYOUT) if c in frame.columns}
    for col, values in (extras | mne).items():
        part[col] = values
    for col in dim_cols:
        part[col] = part[col].astype("string")
    # Sort first, the way tidy_frame does (stable, dimensions then date), so
    # its own sort keeps this order and the extra columns stay aligned.
    part = part.sort_values([*dim_cols, "date"], kind="stable").reset_index(drop=True)
    tidy = tidy_frame(part, dim_cols)
    tidy["unit_mult"] = pd.to_numeric(part["unit_mult"], errors="coerce").astype(
        "Int64"
    )
    tidy["flag"] = part["flag"].astype("string")
    for col in ("note_ref", *mne):
        tidy[col] = part[col].astype("string")
    tidy.attrs["notes"] = frame.attrs.get("notes", {})
    return tidy


def _finish(
    frame: pd.DataFrame, dataset: str, *, tidy: bool, as_polars: bool
) -> pd.DataFrame | pl.DataFrame:
    """
    This function applies the opt-in output options to a default-shape result.

    Args:
        frame (pd.DataFrame): The default-shape result.
        dataset (str): The dataset name.
        tidy (bool): Reshape into the tidy long shape.
        as_polars (bool): Return a polars DataFrame instead of pandas.

    Returns:
        pd.DataFrame | pl.DataFrame: The result in the requested shape.
    """
    if tidy:
        frame = _to_tidy(frame, dataset)
    return _to_polars(frame, "pybea-client") if as_polars else frame
