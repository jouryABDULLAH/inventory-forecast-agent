"""Compact summaries of validated sales and inventory data."""

import pandas as pd


def summarize_transactions(transactions: pd.DataFrame) -> dict:
    """Describe available transactions without returning individual records."""
    dates = transactions["datetime"]
    return {
        "date_range": None
        if transactions.empty
        else [dates.min().date().isoformat(), dates.max().date().isoformat()],
        "branches": sorted(transactions["branch"].unique().tolist()),
        "product_count": int(transactions["sku"].nunique()),
        "products": (
            transactions[["sku", "product_name"]]
            .drop_duplicates()
            .sort_values(["sku", "product_name"])
            .to_dict(orient="records")
        ),
        "transaction_count": int(transactions["transaction_id"].nunique()),
        "available_fields": list(
            transactions.attrs.get("source_columns", transactions.columns.tolist())
        ),
    }


def summarize_inventory(inventory: pd.DataFrame) -> dict:
    """Describe stock data without returning individual records."""
    return {
        "branches": sorted(inventory["branch"].unique().tolist()),
        "product_count": int(inventory["sku"].nunique()),
        "record_count": len(inventory),
        "available_fields": list(inventory.attrs.get("source_columns", inventory.columns.tolist())),
    }
