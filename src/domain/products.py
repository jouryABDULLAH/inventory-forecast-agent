"""Shared product labels from available transaction history."""

import pandas as pd


def product_names_by_sku(transactions: pd.DataFrame) -> dict[str, str]:
    """Choose the alphabetically first nonempty name per SKU; unknown names are absent."""
    if "product_name" not in transactions.columns:
        return {}
    names = transactions.dropna(subset=["sku", "product_name"])
    names = names.loc[names["product_name"].str.strip().ne("")]
    return names.groupby("sku")["product_name"].min().to_dict()
