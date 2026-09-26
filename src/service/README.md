# Sheets service

Runtime inventory comes from `db.get_inventory_state()` in `demo.sqlite3`.
Transactions continue to be read from Sheets. On startup, empty inventory is seeded;
existing inventory is compared against Sheets by row count and a SHA-256 checksum
of sorted branch/SKU and stock values. Differences are logged with affected pairs,
never overwritten. If the comparison cannot run, startup logs a warning and keeps
the existing inventory.

Run `python -m scripts.reset_demo` from the project root for an explicit demo reset.
It asks for confirmation; `--yes` skips the prompt. The reset fetches and validates
the sheet first, then clears orders, transfers, completed batches, any proposals
and their foreign-key-dependent line tables, and replaces inventory in one SQLite
transaction. Failures roll back all row changes. It prints deletion counts and the
number of inventory rows loaded. No proposal tables are created by this command.
The reusable function is `src.service.db.reset_demo()`; it does not prompt.
Stop the app before resetting and start a new conversation afterward so retained
chat context does not refer to the previous demo state. Google Sheets is read-only.

`sheets.py` reads any tab as a DataFrame without business rules. `schema.py`
defines canonical fields, aliases, and formats. `data.py` applies those rules
after reading. Business tools should import the loaders from `data.py`.

Set `GOOGLE_SHEETS_SPREADSHEET_ID` in `.env` to the ID from the workbook URL.
The reader reuses root `auth.py` and `scopes.py`; run from the project root.
The first read may trigger the existing OAuth consent flow. Imports do not
authenticate or fetch data.

```python
from src.service.data import load_inventory, load_transactions

transactions = load_transactions()  # Reads only the transactions tab
inventory = load_inventory()  # Reads only the inventory tab
```

Canonical fields are required and non-null:

| Dataset | String fields | Numeric fields | Datetime fields |
| --- | --- | --- | --- |
| Transactions | transaction_id, branch, sku, product_name | quantity, unit_price | datetime |
| Inventory | branch, sku | current_stock, incoming_qty, reserved_qty, coverage_period | — |

Any additional fields, including an `inventory` label column, are retained.
Coverage units are not inferred or converted. Quantities allow fractions and
negative values; business rules such as returns handling belong in the tools.

Matching canonical headers use identity mapping. Configured aliases such as
`SKU` or `item_code` map to `sku`. Customize schemas without changing the reader
or loaders:

```python
from dataclasses import replace

from src.service.data import load_transactions
from src.service.schema import TRANSACTIONS_SCHEMA

custom = replace(
    TRANSACTIONS_SCHEMA,
    column_mapping={"Item Number": "sku", "Units Sold": "quantity"},
    datetime_format="%d/%m/%Y %H:%M",
    thousands_separator=",",
)
sales = load_transactions("Sales export", schema=custom)
```

Explicit mappings use source-header → canonical-name pairs. They override aliases;
ambiguous mappings that produce duplicate canonical columns fail clearly.
No LLM or fuzzy inference is used. Add or change required fields in the schema.

The reader uses displayed cell values to preserve IDs with leading zeros.
Dates default to ISO 8601; other formats require an explicit `datetime_format`.
Datetimes normalize to UTC (timezone-naive values are treated as UTC).
Numbers default to a decimal point with no thousands separator; configure both
separators for other locales. Currency symbols and units are not stripped or
guessed. Invalid values raise `DataValidationError` with the tab, field, and
original sheet row numbers rather than being silently replaced with zero.

The first row must contain unique, non-empty headers. Blank data rows are skipped;
short rows are padded with missing values and validated afterward. A header-only
tab produces a typed empty DataFrame; a completely empty tab lacks required fields
and fails validation. Extra columns and their values are preserved. Source row
numbers are retained as the `sheet_row` index. Each loader call reads fresh data.
