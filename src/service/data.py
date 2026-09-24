"""Read sheets, normalize explicit schemas, and return validated DataFrames."""

import logging
import math
from collections import Counter

import pandas as pd

from src.service.schema import INVENTORY_SCHEMA, TRANSACTIONS_SCHEMA, DataSchema
from src.service.sheets import read_sheet

logger = logging.getLogger(__name__)

class DataValidationError(ValueError):
    """Sheet data does not satisfy the selected canonical schema."""


def normalize_frame(frame: pd.DataFrame, schema: DataSchema, *, source: str) -> pd.DataFrame:
    """Return a normalized copy, retaining extra columns and original row labels."""
    aliases: dict[str, str] = {}

    for canonical, names in schema.aliases.items():
        if canonical not in schema.fields:
            raise DataValidationError(f"{source}: unknown alias target {canonical!r}.")
        
        for name in names:
            if name in aliases and aliases[name] != canonical:
                raise DataValidationError(f"{source}: ambiguous alias {name!r}.")
            
            if name in schema.fields and name != canonical:
                raise DataValidationError(f"{source}: alias {name!r} shadows a canonical field.")
            
            aliases[name] = canonical

    for actual, canonical in schema.column_mapping.items():
        if actual not in frame.columns or canonical not in schema.fields:
            raise DataValidationError(
                f"{source}: invalid explicit mapping {actual!r} -> {canonical!r}."
            )

    names = [
        schema.column_mapping.get(name, name if name in schema.fields else aliases.get(name, name))
        for name in frame.columns
    ]

    duplicates = [name for name, count in Counter(names).items() if count > 1]

    if duplicates:
        raise DataValidationError(
            f"{source}: multiple columns map to the same field: {', '.join(duplicates)}."
        )
    
    result = frame.copy()
    result.attrs["source_columns"] = frame.columns.tolist()
    result.columns = names

    for target, (date_column, time_column) in schema.datetime_parts.items():
        if schema.fields.get(target) != "datetime":
            raise DataValidationError(f"{source}: invalid datetime target {target!r}.")
        if target not in result and date_column in result and time_column in result:
            dates = result[date_column].astype("string").str.strip().replace("", pd.NA)
            times = result[time_column].astype("string").str.strip().replace("", pd.NA)
            result[target] = dates + " " + times

    missing = [name for name in schema.fields if name not in result.columns]

    if missing:
        raise DataValidationError(f"{source}: missing required fields: {', '.join(missing)}.")

    for name, kind in schema.fields.items():
        values = result[name].astype("string").str.strip().replace("", pd.NA)
        if kind == "string":
            converted = values
            invalid = converted.isna()
        elif kind == "number":
            if (
                not schema.decimal_separator
                or schema.decimal_separator == schema.thousands_separator
            ):
                raise DataValidationError(f"{source}: invalid numeric separator configuration.")
            
            if schema.thousands_separator:
                values = values.str.replace(schema.thousands_separator, "", regex=False)

            values = values.str.replace(schema.decimal_separator, ".", regex=False)
            # Arabic decimal/thousands marks have unambiguous numeric meanings.
            values = values.str.replace("\u066b", ".", regex=False).str.replace(
                "\u066c", "", regex=False
            )
            converted = pd.to_numeric(values, errors="coerce").astype("Float64")
            invalid = converted.isna() | ~converted.map(
                lambda value: pd.notna(value) and math.isfinite(value)
            )
        elif kind == "datetime":

            converted = pd.to_datetime(
                values, format=schema.datetime_format, errors="coerce", utc=True
            )

            invalid = converted.isna()
        else:
            raise DataValidationError(f"{source}: unsupported type {kind!r} for {name!r}.")

        if invalid.any():
            rows = ", ".join(str(row) for row in result.index[invalid][:10])
            raise DataValidationError(
                f"{source}: field {name!r} requires non-empty {kind} values; "
                f"invalid row(s): {rows}."
            )
        result[name] = converted
    return result


def _load(sheet_name: str, schema: DataSchema) -> pd.DataFrame:
    frame = read_sheet(sheet_name)
    try:
        result = normalize_frame(frame, schema, source=sheet_name)
    except DataValidationError:
        logger.exception("Validation failed for tab %r; actual headers=%s", sheet_name,
                         list(frame.columns))
        raise
    logger.info("Validated tab %r: %d rows", sheet_name, len(result))
    return result


def load_transactions(
    sheet_name: str = "transactions", *, schema: DataSchema = TRANSACTIONS_SCHEMA
) -> pd.DataFrame:
    """Load sales data using the selected schema; all column rules live in schema.py."""
    return _load(sheet_name, schema)


def load_inventory(
    sheet_name: str = "inventory", *, schema: DataSchema = INVENTORY_SCHEMA
) -> pd.DataFrame:
    """Load stock data using the selected schema; all column rules live in schema.py."""
    return _load(sheet_name, schema)
