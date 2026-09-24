"""Generic Google Sheets access. No business columns or schemas belong here."""

import logging
import os
from collections import Counter

import pandas as pd
from dotenv import load_dotenv

logger = logging.getLogger(__name__)

class SheetReadError(ValueError):
    """A sheet could not be read as a table."""


def _create_client():
    # Reuse the application's existing OAuth flow and scope configuration.
    from googleapiclient.discovery import build

    from auth import get_credentials
    from scopes import SCOPES

    return build("sheets", "v4", credentials=get_credentials(SCOPES), cache_discovery=False)


def read_sheet(sheet_name: str) -> pd.DataFrame:
    """Read any tab's first-row headers and data, preserving displayed cell values.

    Configure GOOGLE_SHEETS_SPREADSHEET_ID in the environment or .env.
    The index records original sheet row numbers for validation errors.
    """
    load_dotenv()
    spreadsheet_id = os.getenv("GOOGLE_SHEETS_SPREADSHEET_ID", "").strip()
    if not spreadsheet_id:
        raise SheetReadError("Set GOOGLE_SHEETS_SPREADSHEET_ID in the environment or .env.")
    if not sheet_name.strip():
        raise SheetReadError("The sheet name must not be empty.")

    from googleapiclient.errors import HttpError

    logger.info("Reading Google Sheets tab %r", sheet_name)
    client = None
    try:
        client = _create_client()
        response = (
            client.spreadsheets()
            .values()
            .get(
                spreadsheetId=spreadsheet_id,
                range="'" + sheet_name.replace("'", "''") + "'",
                majorDimension="ROWS",
                valueRenderOption="FORMATTED_VALUE",
            )
            .execute(num_retries=5)
        )
    except HttpError as exc:
        reason = exc._get_reason().strip()
        logger.error("Google Sheets tab %r: HTTP %s: %s", sheet_name, exc.resp.status, reason)
        detail = f" Google Sheets says: {reason}" if reason else ""
        raise SheetReadError(
            f"Could not read sheet {sheet_name!r} (HTTP {exc.resp.status}).{detail}"
        ) from exc
    except Exception:
        logger.exception("Google Sheets connection/read failed for tab %r", sheet_name)
        raise
    finally:
        if client is not None:
            client.close()

    try:
        frame = _rows_to_frame(response.get("values", []), sheet_name)
    except SheetReadError:
        logger.exception("Invalid table in Google Sheets tab %r", sheet_name)
        raise
    logger.info("Read tab %r: %d rows; headers=%s", sheet_name, len(frame), list(frame.columns))
    return frame


def _rows_to_frame(rows: list[list], sheet_name: str) -> pd.DataFrame:

    if not rows:
        return pd.DataFrame(index=pd.Index([], name="sheet_row"))
    
    headers = [
        str(value).strip() 
        if value is not None 
        else "" 
        for value in rows[0]
    ]

    if any(not header for header in headers):
        raise SheetReadError(f"Sheet {sheet_name!r}: row 1 contains an empty column header.")

    duplicates = [name for name, count in Counter(headers).items() if count > 1]

    if duplicates:
        raise SheetReadError(f"Sheet {sheet_name!r}: duplicate headers: {', '.join(duplicates)}.")

    records, row_numbers = [], []
       
    for row_number, row in enumerate(rows[1:], start=2):

        if not any(value is not None and str(value).strip() for value in row):
            continue

        if len(row) > len(headers):
            raise SheetReadError(
                f"Sheet {sheet_name!r}: row {row_number} has values without column headers."
            )
        records.append([*row, *([None] * (len(headers) - len(row)))])
        row_numbers.append(row_number)
        
    return pd.DataFrame(records, columns=headers, index=pd.Index(row_numbers, name="sheet_row"))
