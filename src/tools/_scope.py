"""Reject unknown identifiers before tool filtering; do not guess aliases."""


def validate_scope(frame, branch_id=None, product_id=None):
    for field, value in (("branch", branch_id), ("sku", product_id)):
        if value is not None and value not in frame[field].values:
            valid = ", ".join(sorted(frame[field].dropna().unique()))
            raise ValueError(f"Unknown {field}: {value!r}. Available values: {valid}.")
