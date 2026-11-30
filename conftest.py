"""
Test setup: no real Telegram, Google or OpenAI calls.
A fake in-memory spreadsheet stands in for Google Sheets.
"""

import os
import sys
import types

import gspread
import pytest
from gspread.utils import a1_to_rowcol

# bot.py connects to Google when imported, so fake the settings and the connection first.
os.environ.update(BOT_TOKEN="test", SHEET_ID="test", OPENAI_API_KEY="test", GOOGLE_CREDS="{}")
gspread.service_account_from_dict = lambda info: types.SimpleNamespace(open_by_key=lambda key: None)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bot  # noqa: E402


class FakeSheet:
    def __init__(self, rows=None):
        self.rows = [list(r) for r in (rows or [])]

    def _set(self, row, col, value):          # 1-based, like Google Sheets
        while len(self.rows) < row:
            self.rows.append([])
        r = self.rows[row - 1]
        while len(r) < col:
            r.append("")
        r[col - 1] = str(value)

    def get_all_values(self):
        width = max((len(r) for r in self.rows), default=0)
        return [r + [""] * (width - len(r)) for r in self.rows]

    def update(self, range_name, values, value_input_option=None):
        row, col = a1_to_rowcol(range_name.split(":")[0])
        for j, v in enumerate(values[0]):
            self._set(row, col + j, v)

    def append_row(self, values, value_input_option=None):
        self.rows.append([str(v) for v in values])

    def append_rows(self, values, value_input_option=None):
        for v in values:
            self.append_row(v)

    def batch_update(self, updates):
        for u in updates:
            row, col = a1_to_rowcol(u["range"])
            self._set(row, col, u["values"][0][0])

    def delete_rows(self, index):
        del self.rows[index - 1]

    def clear(self):
        self.rows = []


class FakeBook:
    def __init__(self, tabs):
        self.tabs = tabs

    def worksheet(self, name):
        if name not in self.tabs:
            raise gspread.WorksheetNotFound(name)
        return self.tabs[name]

    def add_worksheet(self, title, rows, cols):
        self.tabs[title] = FakeSheet()
        return self.tabs[title]


def month_block(label, flight_rows=3):
    """Rows for one month block, shaped like the real Masterfile."""
    width = 15
    blank = [""] * width
    header = list(blank); header[0] = label; header[1] = "DATE"   # label row
    sub1 = list(blank)
    sub2 = list(blank)
    flights = [list(blank) for _ in range(flight_rows)]
    totals = list(blank); totals[8] = "TOTAL CARRIED FORWARD"
    return [header, sub1, sub2] + flights + [totals]


@pytest.fixture
def book(monkeypatch):
    rows = [[""] * 15] + month_block("APR 26")          # block starts at sheet row 2
    remarks = [["TYPE", "MARKING"], ["A321 NEO", "9V-NCM"], ["A320 NEO", "9V-TNH"]]
    users = [["Telegram ID", "Name", "Role"], ["111", "Saelin", "owner"],
             ["222", "Friend", "user"], ["not a number", "", "user"]]
    fake = FakeBook({"Masterfile": FakeSheet(rows), "Remarks": FakeSheet(remarks),
                     "Users": FakeSheet(users)})
    monkeypatch.setattr(bot, "book", fake)
    monkeypatch.setattr(bot, "_users", {"roles": {}, "loaded_at": 0.0})
    monkeypatch.setattr(bot.time, "sleep", lambda s: None)
    return fake
