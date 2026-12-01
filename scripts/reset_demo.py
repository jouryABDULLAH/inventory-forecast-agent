"""Reset local demo state from Sheets: python -m scripts.reset_demo [--yes]."""

import argparse

from src.service import db


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--yes", action="store_true", help="Skip confirmation.")
    args = parser.parse_args()
    if not args.yes:
        try:
            answer = input("This deletes all proposals, orders, and transfers. Continue? y/N ")
        except (EOFError, KeyboardInterrupt):
            answer = ""
        if answer.strip().lower() != "y":
            print("Reset cancelled.")
            return 0
    try:
        db.init_db()
        result = db.reset_demo()
    except Exception as exc:
        print(f"Reset failed; no demo rows were reset: {exc}")
        return 1
    for table, count in result["rows_deleted"].items():
        print(f"{table}: {count} rows deleted")
    print(f"Inventory: {result['inventory_rows_loaded']} rows loaded from Sheets.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
