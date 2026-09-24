"""Sheets boundary tests using local rows; no credentials or network needed."""

from dataclasses import replace
from unittest.mock import MagicMock

import pandas as pd
import pytest
from googleapiclient.errors import HttpError

from src.service import data, sheets
from src.service.data import DataValidationError, normalize_frame
from src.service.schema import INVENTORY_SCHEMA, TRANSACTIONS_SCHEMA
from src.service.sheets import SheetReadError, _rows_to_frame


@pytest.fixture
def transactions():
    return _rows_to_frame(
        [
            list(TRANSACTIONS_SCHEMA.fields) + ["notes"],
            ["0001", "2026-09-21T09:00:00+03:00", "01", "00042", "Widget", "2.5", "10", "keep"],
        ],
        "transactions",
    )


def test_identity_mapping_types_extras_and_no_mutation(transactions):
    original = transactions.copy(deep=True)
    result = normalize_frame(transactions, TRANSACTIONS_SCHEMA, source="transactions")
    assert result.loc[2, "sku"] == "00042"
    assert result.loc[2, "transaction_id"] == "0001"
    assert result.loc[2, "branch"] == "01"
    assert result.loc[2, "quantity"] == 2.5
    assert str(result["quantity"].dtype) == "Float64"
    assert result.loc[2, "datetime"] == pd.Timestamp("2026-09-21T06:00:00Z")
    assert result.loc[2, "notes"] == "keep"
    pd.testing.assert_frame_equal(original, transactions)


def test_aliases_and_explicit_mapping(transactions):
    frame = transactions.rename(
        columns={"sku": "item_code", "quantity": "Units", "branch": "store"}
    )
    schema = replace(TRANSACTIONS_SCHEMA, column_mapping={"Units": "quantity"})
    result = normalize_frame(frame, schema, source="custom")
    assert result.loc[2, "quantity"] == 2.5
    assert result.loc[2, "sku"] == "00042"
    assert result.loc[2, "branch"] == "01"


def test_missing_required_columns(transactions):
    with pytest.raises(DataValidationError, match="transactions: missing required fields: sku"):
        normalize_frame(
            transactions.drop(columns="sku"), TRANSACTIONS_SCHEMA, source="transactions"
        )


def test_split_datetime_and_sar_price(transactions):
    frame = transactions.drop(columns="datetime").rename(
        columns={"sku": "SKU", "unit_price": "unit_price_sar"}
    )
    frame["date"], frame["time"] = "2026-09-01", "09:30:00"
    original = frame.copy(deep=True)
    result = normalize_frame(frame, TRANSACTIONS_SCHEMA, source="transactions")
    assert result.loc[2, "datetime"] == pd.Timestamp("2026-09-01T09:30:00Z")
    assert result.loc[2, "unit_price"] == 10.0
    assert result.loc[2, "sku"] == "00042"
    assert result.loc[2, "date"] == "2026-09-01"
    pd.testing.assert_frame_equal(frame, original)


@pytest.mark.parametrize("time", ["", None, "invalid"])
def test_split_datetime_rejects_invalid_parts(transactions, time):
    frame = transactions.drop(columns="datetime")
    frame["date"], frame["time"] = "2026-09-01", time
    with pytest.raises(DataValidationError, match="field 'datetime'.*row.*2"):
        normalize_frame(frame, TRANSACTIONS_SCHEMA, source="transactions")


def test_existing_datetime_takes_precedence(transactions):
    transactions["date"], transactions["time"] = "invalid", "invalid"
    result = normalize_frame(transactions, TRANSACTIONS_SCHEMA, source="transactions")
    assert result.loc[2, "datetime"] == pd.Timestamp("2026-09-21T06:00:00Z")


def test_ambiguous_mapping_is_rejected(transactions):
    transactions["SKU"] = "different"
    with pytest.raises(DataValidationError, match="multiple columns.*sku"):
        normalize_frame(transactions, TRANSACTIONS_SCHEMA, source="transactions")


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("quantity", "bad"),
        ("quantity", "inf"),
        ("unit_price", ""),
        ("datetime", "not-a-date"),
        ("datetime", "01/02/2026"),
        ("sku", " "),
    ],
)
def test_bad_values_identify_source_field_and_row(transactions, column, value):
    transactions.loc[2, column] = value
    with pytest.raises(DataValidationError, match=f"transactions: field '{column}'.*row.*2"):
        normalize_frame(transactions, TRANSACTIONS_SCHEMA, source="transactions")


def test_explicit_date_and_numeric_formats(transactions):
    transactions.loc[2, "datetime"] = "21/09/2026 09:00"
    transactions.loc[2, "unit_price"] = "1.234,50"
    schema = replace(
        TRANSACTIONS_SCHEMA,
        datetime_format="%d/%m/%Y %H:%M",
        decimal_separator=",",
        thousands_separator=".",
    )
    # Other numeric fields must use the same configured sheet locale.
    transactions.loc[2, "quantity"] = "2,5"
    result = normalize_frame(transactions, schema, source="transactions")
    assert result.loc[2, "unit_price"] == 1234.5
    assert result.loc[2, "quantity"] == 2.5


@pytest.mark.parametrize("price, expected", [("24\u066b50", 24.5), ("1\u066c234\u066b50", 1234.5)])
def test_arabic_numeric_separators(transactions, price, expected):
    transactions.loc[2, "unit_price"] = price
    result = normalize_frame(transactions, TRANSACTIONS_SCHEMA, source="transactions")
    assert result.loc[2, "unit_price"] == expected


def test_empty_sheet_and_header_only_sheet():
    with pytest.raises(DataValidationError, match="missing required fields"):
        normalize_frame(_rows_to_frame([], "empty"), TRANSACTIONS_SCHEMA, source="empty")
    result = normalize_frame(
        _rows_to_frame([list(INVENTORY_SCHEMA.fields)], "inventory"),
        INVENTORY_SCHEMA,
        source="inventory",
    )
    assert result.empty
    assert str(result["current_stock"].dtype) == "Float64"


def test_generic_rows_pad_missing_cells_and_preserve_source_rows():
    frame = _rows_to_frame([[" arbitrary ", "other"], ["001"], [], ["002", "value"]], "any")
    assert list(frame.columns) == ["arbitrary", "other"]
    assert list(frame.index) == [2, 4]
    assert pd.isna(frame.loc[2, "other"])
    assert frame.loc[4, "arbitrary"] == "002"


@pytest.mark.parametrize("rows", [[["x", "x"]], [["x", ""]], [["x"], ["a", "b"]]])
def test_malformed_headers_and_rows_are_rejected(rows):
    with pytest.raises(SheetReadError):
        _rows_to_frame(rows, "any")


def test_reader_requests_only_named_tab(monkeypatch):
    monkeypatch.setenv("GOOGLE_SHEETS_SPREADSHEET_ID", "workbook-id")
    client = MagicMock()
    request = client.spreadsheets.return_value.values.return_value.get
    request.return_value.execute.return_value = {"values": [["anything"], ["001"]]}
    monkeypatch.setattr(sheets, "_create_client", lambda: client)
    frame = sheets.read_sheet("Manager's tab")
    request.assert_called_once_with(
        spreadsheetId="workbook-id",
        range="'Manager''s tab'",
        majorDimension="ROWS",
        valueRenderOption="FORMATTED_VALUE",
    )
    assert frame.loc[2, "anything"] == "001"
    client.close.assert_called_once()


def test_reader_wraps_http_errors_and_closes_client(monkeypatch):
    monkeypatch.setenv("GOOGLE_SHEETS_SPREADSHEET_ID", "workbook-id")
    client = MagicMock()
    error = HttpError(MagicMock(status=403, reason="Forbidden"), b"{}")
    client.spreadsheets.return_value.values.return_value.get.return_value.execute.side_effect = (
        error
    )
    monkeypatch.setattr(sheets, "_create_client", lambda: client)
    with pytest.raises(SheetReadError, match="inventory.*HTTP 403.*Forbidden"):
        sheets.read_sheet("inventory")
    client.close.assert_called_once()


def test_loaders_select_only_the_two_requested_tabs(monkeypatch, transactions):
    stock = _rows_to_frame(
        [
            list(INVENTORY_SCHEMA.fields) + ["inventory"],
            ["01", "00042", "20", "5", "2", "7", "main"],
        ],
        "inventory",
    )
    reader = MagicMock(side_effect=[transactions, stock])
    monkeypatch.setattr(data, "read_sheet", reader)
    assert data.load_transactions().loc[2, "quantity"] == 2.5
    result = data.load_inventory()
    assert result.loc[2, "current_stock"] == 20
    assert result.loc[2, "inventory"] == "main"
    assert [call.args[0] for call in reader.call_args_list] == ["transactions", "inventory"]
