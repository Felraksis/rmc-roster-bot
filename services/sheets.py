"""
Thin async wrapper around gspread. All blocking calls go through asyncio.to_thread.
This module owns the Google Sheets connection and raw row read/write operations.
Higher-level caching/parsing lives in services/cache.py.
"""
import asyncio
from typing import Any

import gspread
from google.oauth2.service_account import Credentials

from config import config

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.readonly",
]


class SheetsService:
    def __init__(self):
        self._client: gspread.Client | None = None
        self._sheet: gspread.Spreadsheet | None = None
        self._lock = asyncio.Lock()

    def _connect_sync(self):
        creds = Credentials.from_service_account_file(
            config.GOOGLE_CREDENTIALS_PATH, scopes=SCOPES
        )
        self._client = gspread.authorize(creds)
        self._sheet = self._client.open_by_key(config.SHEET_ID)

    async def connect(self):
        await asyncio.to_thread(self._connect_sync)

    def _get_worksheet_sync(self, tab_name: str):
        return self._sheet.worksheet(tab_name)

    async def get_all_records(self, tab_name: str) -> list[dict[str, Any]]:
        def _fn():
            ws = self._get_worksheet_sync(tab_name)
            return ws.get_all_records(numericise_ignore=["all"])
        return await asyncio.to_thread(_fn)

    async def append_row(self, tab_name: str, row: list[Any]) -> int:
        """Appends a row and returns its row number.

        Uses the fast len(get_all_values()) approach, but callers should treat
        the returned row_number as a *best guess* — verify against a unique
        column (e.g. Proposal ID) if correctness is critical.
        """
        def _fn():
            ws = self._get_worksheet_sync(tab_name)
            ws.append_row(row, value_input_option="RAW")
            return len(ws.get_all_values())
        return await asyncio.to_thread(_fn)

    async def find_row_by_column_value(
        self, tab_name: str, column_name: str, value: str
    ) -> int | None:
        """Returns the 1-indexed row number (including header) of the first match, or None."""
        def _fn():
            ws = self._get_worksheet_sync(tab_name)
            headers = ws.row_values(1)
            if column_name not in headers:
                return None
            col_index = headers.index(column_name) + 1
            col_values = ws.col_values(col_index)
            for i, v in enumerate(col_values):
                if i == 0:
                    continue  # header
                if str(v).strip() == str(value).strip():
                    return i + 1
            return None
        return await asyncio.to_thread(_fn)

    async def update_row(self, tab_name: str, row_number: int, row_dict: dict[str, Any]):
        """Updates only the given columns (by header name) on a specific row."""
        def _fn():
            ws = self._get_worksheet_sync(tab_name)
            headers = ws.row_values(1)
            updates = []
            for key, value in row_dict.items():
                if key in headers:
                    col_index = headers.index(key) + 1
                    updates.append({
                        "range": gspread.utils.rowcol_to_a1(row_number, col_index),
                        "values": [[value]],
                    })
            if updates:
                ws.batch_update(updates, value_input_option="USER_ENTERED")
        return await asyncio.to_thread(_fn)

    async def delete_row(self, tab_name: str, row_number: int):
        def _fn():
            ws = self._get_worksheet_sync(tab_name)
            ws.delete_rows(row_number)
        return await asyncio.to_thread(_fn)

    async def get_cell_value(self, tab_name: str, row_number: int, column_header: str) -> Any:
        """Returns the value at (row_number, column_header), or None if out of range."""
        def _fn():
            ws = self._get_worksheet_sync(tab_name)
            headers = ws.row_values(1)
            if column_header not in headers:
                return None
            col_index = headers.index(column_header) + 1
            try:
                return ws.cell(row_number, col_index).value
            except gspread.exceptions.APIError:
                return None
        return await asyncio.to_thread(_fn)


sheets_service = SheetsService()