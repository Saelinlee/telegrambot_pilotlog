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
os.environ.update(BOT_TOKEN="test", SHEET_ID="test", OPENAI_API_KEY="test", GOOGLE_CREDS="{}",
                  ALLOWED_USERS="111, 222")
gspread.service_account_from_dict = lambda info: types.SimpleNamespace(open_by_key=lambda key: None)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bot  # noqa: E402


class FakeSheet:
    def __init__(self, rows=None, title=""):
        self.rows = [list(r) for r in (rows or [])]
        self.title = title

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
        for name, ws in tabs.items():
            ws.title = name

    def worksheets(self):
        return list(self.tabs.values())

    def worksheet(self, name):
        if name not in self.tabs:
            raise gspread.WorksheetNotFound(name)
        return self.tabs[name]

    def add_worksheet(self, title, rows, cols):
        self.tabs[title] = FakeSheet(title=title)
        return self.tabs[title]

    def add_month(self, label, pages=1, flight_rows=3):
        self.tabs[label] = FakeSheet(month_rows(pages, flight_rows), title=label)
        return self.tabs[label]


def month_rows(pages=1, flight_rows=3):
    """One month tab shaped like the real logbook. With pages=1:
    sheet row 2 = brought forward, rows 3-4 = headers, rows 5-7 = flights, row 8 = carried forward."""
    width = 17
    blank = [""] * width
    rows = [list(blank)]
    for _ in range(pages):
        bf = list(blank); bf[8] = "TOTALS BROUGHT FORWARD"
        h1 = list(blank); h1[1] = "DATE"; h1[2] = "AIRCRAFT"
        h2 = list(blank); h2[10] = "IN CHARGE"; h2[11] = "SECOND"; h2[12] = "IN CHARGE"
        flights = [list(blank) for _ in range(flight_rows)]
        cf = list(blank); cf[8] = "TOTAL CARRIED FORWARD"
        rows += [bf, h1, h2] + flights + [cf]
    return rows


@pytest.fixture
def book(monkeypatch):
    remarks = [["TYPE", "MARKING"], ["A321 NEO", "9V-NCM"], ["A320 NEO", "9V-TNH"]]
    fake = FakeBook({"APR 26": FakeSheet(month_rows()), "Remarks": FakeSheet(remarks)})
    monkeypatch.setattr(bot, "book", fake)
    monkeypatch.setattr(bot.time, "sleep", lambda s: None)
    monkeypatch.setattr(bot, "_fleet_cache", {"map": None, "at": 0.0})
    return fake