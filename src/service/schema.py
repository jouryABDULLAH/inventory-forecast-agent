"""Canonical contracts and explicit mappings; no LLM or inferred column semantics."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal

ColumnType = Literal["string", "number", "datetime"]


@dataclass(frozen=True)
class DataSchema:
    """All listed fields are required and non-null; additional columns are allowed.

    Aliases map canonical names to accepted sheet headers. column_mapping maps
    actual sheet headers to canonical names and takes precedence over aliases.
    """

    fields: Mapping[str, ColumnType]
    aliases: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    column_mapping: Mapping[str, str] = field(default_factory=dict)
    datetime_format: str = "ISO8601"
    decimal_separator: str = "."
    thousands_separator: str | None = None
    # Canonical datetime target -> source date and time columns, used if target is absent.
    datetime_parts: Mapping[str, tuple[str, str]] = field(default_factory=dict)


COLUMN_ALIASES = {
    "unit_price": ("unit_price_sar",),
    "sku": ("SKU", "product_id", "item_code"),
    "quantity": ("qty", "units_sold"),
    "branch": ("store", "location"),
    "current_stock": ("Current_stock",),
    "incoming_qty": ("Incoming_qty",),
}

TRANSACTIONS_SCHEMA = DataSchema(
    fields={
        "transaction_id": "string",
        "datetime": "datetime",
        "branch": "string",
        "sku": "string",
        "product_name": "string",
        "quantity": "number",
        "unit_price": "number",
    },
    aliases={key: COLUMN_ALIASES[key] for key in ("sku", "quantity", "branch", "unit_price")},
    datetime_parts={"datetime": ("date", "time")},
)

INVENTORY_SCHEMA = DataSchema(
    fields={
        "branch": "string",
        "sku": "string",
        "current_stock": "number",
        "incoming_qty": "number",
        "reserved_qty": "number",
    },
    aliases={
        key: COLUMN_ALIASES[key] for key in ("sku", "branch", "current_stock", "incoming_qty")
    },
)
