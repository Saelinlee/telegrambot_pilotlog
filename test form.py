"""Logging a flight in one message: parsing, the confirmation screen, Save and Next sector."""
import asyncio
import itertools
import types
from datetime import date, datetime, timezone

import pytest

import bot

TAILS = {"9V-NCM": "A321 NEO", "9V-TNH": "A320 NEO", "9V-TRP": "A320 CEO"}
TODAY = date(2026, 4, 4)
_ids = itertools.count(100)


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    # 4-Apr-26 02:00 UTC: just after an overnight sector that left at 23:03 on 3-Apr
    monkeypatch.setattr(bot, "now_utc", lambda: datetime(2026, 4, 4, 2, 0, tzinfo=timezone.utc))


# ---------- Reading the message ----------
def parse(text):
    return bot.parse_free(text, TAILS, TODAY)


def test_full_message_any_order():
    found, problems = parse("Khor Yong Kok 2303-0106 WSSS-VVTS P1 NCM 3/4")
    assert problems == []
    assert found == {"captain": "KHOR YONG KOK", "dep": "23:03", "arr": "01:06", "from": "WSSS",
                     "to": "VVTS", "capacity": "P1 U/S", "marking": "9V-NCM", "type": "A321 NEO",
                     "date": "2026-04-03"}


@pytest.mark.parametrize("text", [
    "3/4 9V-NCM P1 U/S WSSS→VVTS 23:03-01:06 Khor Yong Kok",
    "3-Apr ncm p1u/s wsss > vvts 2303 - 0106 khor yong kok",
    "3/4/26, NCM, P1, WSSS-VVTS, 2303, 0106, Khor Yong Kok",
    "03-APR-26 | 9VNCM | P1 | WSSS-VVTS | 2303-0106 | Capt Khor Yong Kok",
])
def test_forgiving_separators(text):
    found, problems = parse(text)
    assert problems == []
    assert (found["date"], found["marking"], found["capacity"], found["from"], found["to"],
            found["dep"], found["arr"], found["captain"]) == (
        "2026-04-03", "9V-NCM", "P1 U/S", "WSSS", "VVTS", "23:03", "01:06", "KHOR YONG KOK")


def test_four_letter_names_are_not_airports():
    found, _ = parse("WSSS-VVTS John Khor Lian")
    assert found["from"] == "WSSS" and found["captain"] == "JOHN KHOR LIAN"


def test_note_kept_separately():
    found, _ = parse("NCM P2 note: gusty, go-around at 500ft")
    assert found["notes"] == "gusty, go-around at 500ft" and "captain" not in found


def test_unknown_tail_and_unreadable_bits():
    _, problems = parse("9V-XXX P2 25:00-0100")
    assert any("9V-XXX isn't in the Remarks" in p for p in problems)
    assert any("25:00" in p or "2500" in p for p in problems)


def test_lone_times_need_a_pair():
    _, problems = parse("NCM 2303")
    assert any("2303-0106" in p for p in problems)


@pytest.mark.parametrize("token,expected", [
    ("3/11", date(2025, 11, 3)),       # November hasn't happened yet in April 2026: last year
    ("3/4", date(2026, 4, 3)), ("3-NOV-26", date(2026, 11, 3)), ("2026-04-03", date(2026, 4, 3)),
    ("TODAY", TODAY), ("YESTERDAY", date(2026, 4, 3)), ("31/2", None),
])
def test_dates(token, expected):
    assert bot._date_token(token, TODAY) == expected


# ---------- Day/night: must match the sheet formula ----------
@pytest.mark.parametrize("dep,arr,night", [
    # Expected values are what the sheet's K-N formula gives for the same flights
    # (checked in LibreOffice), and they match the March 2026 paper log.
    ("23:03", "01:06", 0), ("07:00", "11:06", 6), ("09:26", "12:34", 94),
    ("11:50", "14:43", 173), ("05:30", "08:27", 0), ("22:00", "12:00", 120),
])
def test_night_split_matches_sheet(dep, arr, night):
    assert bot.night_minutes(dep, arr) == night


def test_missing_date_uses_latest_departure():
    assert bot.latest_departure_date("23:03") == date(2026, 4, 3)    # 23:03 hasn't happened yet today
    assert bot.latest_departure_date("01:00") == date(2026, 4, 4)


# ---------- The chat ----------
class Chat:
    def __init__(self):
        self.msgs, self.alerts = {}, []

    def post(self, text, markup=None):
        mid = next(_ids)
        self.msgs[mid] = {"text": text, "markup": markup}

        async def edit_text(t, reply_markup=None, **kw):
            self.msgs[mid] = {"text": t, "markup": reply_markup}
        return types.SimpleNamespace(message_id=mid, edit_text=edit_text)

    def buttons(self, mid=None):
        m = self.msgs[mid or self.last]["markup"]
        return [b.text for row in m.inline_keyboard for b in row] if m else []

    @property
    def last(self):
        return max(self.msgs)


class Pilot:
    def __init__(self, chat, uid=111):
        self.chat, self.uid = chat, uid

        async def edit_message_reply_markup(chat_id, mid, reply_markup=None):
            chat.msgs[mid]["markup"] = reply_markup

        async def send_chat_action(*a, **k):
            pass
        self.ctx = types.SimpleNamespace(bot=types.SimpleNamespace(
            edit_message_reply_markup=edit_message_reply_markup, send_chat_action=send_chat_action))

    def _update(self, message=None, query=None):
        return types.SimpleNamespace(effective_user=types.SimpleNamespace(id=self.uid),
                                     effective_chat=types.SimpleNamespace(id=1),
                                     message=message, effective_message=message or query.message,
                                     callback_query=query)

    def send(self, text):
        chat = self.chat

        async def reply_text(t, reply_markup=None, **kw):
            return chat.post(t, reply_markup)
        m = types.SimpleNamespace(text=text, reply_text=reply_text)
        handler = bot.log_cmd if text.startswith("/log") else bot.form_text
        asyncio.run(handler(self._update(message=m), self.ctx))

    def tap(self, label_start, mid=None):
        chat = self.chat
        mid = mid or chat.last
        data = next(b.callback_data for row in chat.msgs[mid]["markup"].inline_keyboard
                    for b in row if b.text.startswith(label_start))

        async def edit(text, reply_markup=None):
            chat.msgs[mid] = {"text": text, "markup": reply_markup}

        async def edit_markup(reply_markup=None):
            chat.msgs[mid]["markup"] = reply_markup

        async def answer(text=None, show_alert=False):
            if text:
                chat.alerts.append(text)

        async def reply_text(t, reply_markup=None, **kw):
            return chat.post(t, reply_markup)
        q = types.SimpleNamespace(data=data, answer=answer, edit_message_text=edit,
                                  edit_message_reply_markup=edit_markup,
                                  message=types.SimpleNamespace(message_id=mid, reply_text=reply_text))
        asyncio.run(bot.form_button(self._update(query=q), self.ctx))

    @property
    def screen(self):
        return self.chat.msgs[self.chat.last]["text"]


@pytest.fixture
def pilot(book):
    return Pilot(Chat())


FLIGHT = "3/4 NCM P1 WSSS-VVTS 2303-0106 Khor Yong Kok"


def test_log_shows_the_guide(pilot):
    pilot.send("/log")
    assert "3/11 NCM P1 WSSS-VVTS 2303-0106 Khor Yong Kok" in pilot.screen
    pilot.send("✈️ Log flight")
    assert "Send the flight in one message" in pilot.screen


def test_one_message_then_save(pilot, book):
    pilot.send(FLIGHT)
    s = pilot.screen
    assert "✈️ WSSS → VVTS" in s
    assert "🛩 A321 NEO 9V-NCM · P1 U/S · Capt KHOR YONG KOK" in s
    assert "🕐 3-Apr 23:03 → 4-Apr 01:06 UTC" in s          # overnight: arrival date shown
    assert "⏱ Flight time: 2 h 03 min" in s and "Day 2:03 · Night 0:00" in s
    assert pilot.chat.buttons() == ["✅ Save", "✏️ Edit", "❌ Cancel"]
    pilot.tap("✅ Save")
    assert "✅ Saved · Logged in APR 26, row 5" in pilot.screen
    assert book.tabs["APR 26"].get_all_values()[4][1:10] == [
        "2026-04-03", "A321 NEO", "9V-NCM", "KHOR YONG KOK", "P1 U/S", "WSSS", "VVTS", "23:03", "01:06"]


def test_missing_parts_are_asked_for(pilot):
    pilot.send("/log")
    pilot.send("NCM P1 WSSS-VVTS")
    assert "Still need: times (e.g. 2303-0106), captain's name" in pilot.screen
    assert pilot.chat.buttons() == ["❌ Cancel"]
    pilot.send("2303-0106 Khor Yong Kok")
    assert "⏱ Flight time: 2 h 03 min" in pilot.screen
    assert "3-Apr 23:03" in pilot.screen                    # no date given: latest departure


def test_next_sector(pilot, book):
    pilot.send(FLIGHT)
    pilot.tap("✅ Save")
    pilot.tap("➕ Next sector")
    assert "Still need: P1 or P2, times" in pilot.screen
    assert "VVTS → WSSS" in pilot.screen and "KHOR YONG KOK" in pilot.screen
    pilot.send("P2 0208-0406")
    assert "🕐 4-Apr 02:08 → 4-Apr 04:06 UTC" in pilot.screen
    pilot.tap("✅ Save")
    assert "row 6" in pilot.screen


def test_edit_changes_one_field(pilot):
    pilot.send(FLIGHT)
    pilot.tap("✏️ Edit")
    assert "Send just what to change" in pilot.screen
    pilot.send("P2")
    assert "· P2 ·" in pilot.screen and "✅ Save" in pilot.chat.buttons()


def test_swapped_times_warn(pilot):
    pilot.send("3/4 NCM P1 WSSS-VVTS 0106-2303 Khor")
    assert "21 h 57 min is unusually long" in pilot.screen
    assert "✅ Save" in pilot.chat.buttons()                 # a warning, not a block


def test_same_airport_blocks_save(pilot):
    pilot.send("3/4 NCM P1 WSSS-WSSS 2303-0106 Khor")
    assert "Please fix" in pilot.screen and "same airport" in pilot.screen
    assert "✅ Save" not in pilot.chat.buttons()


def test_route_continuity_warning(pilot):
    pilot.send(FLIGHT)
    pilot.tap("✅ Save")
    pilot.send("4/4 NCM P2 WSSS-VTSP 0500-0700 Khor")
    assert "Your last flight ended at VVTS" in pilot.screen


def test_old_message_buttons_rejected(pilot):
    pilot.send(FLIGHT)
    first = pilot.chat.last
    pilot.send("P2")                                         # a newer summary replaces it
    assert pilot.chat.msgs[first]["markup"] is None          # buttons removed from the old one
    pilot.chat.msgs[first]["markup"] = pilot.chat.msgs[pilot.chat.last]["markup"]   # pretend they stayed
    pilot.tap("✅ Save", mid=first)
    assert "out of date" in pilot.chat.alerts[-1]


def test_cancel(pilot):
    pilot.send(FLIGHT)
    pilot.tap("❌ Cancel")
    assert "Cancelled" in pilot.screen
    assert bot.load_draft(111)[1]["active"] is False


def test_duplicate_refused(pilot, book):
    pilot.send(FLIGHT)
    pilot.tap("✅ Save")
    pilot.send(FLIGHT)
    pilot.tap("✅ Save")
    assert "Already logged" in pilot.screen
    assert book.tabs["APR 26"].get_all_values()[5][1] == ""


def test_pipe_format_still_works(pilot):
    pilot.send("/log 3-Apr-26 | 9V-NCM | KHOR | P2 | WSSS | VVTS | 0530 | 0827")
    assert "⏱ Flight time: 2 h 57 min" in pilot.screen and "✅ Save" in pilot.chat.buttons()


def test_note_shown_and_saved(pilot, book):
    pilot.send(FLIGHT + " note: gusty landing")
    assert "📝 gusty landing" in pilot.screen
    pilot.tap("✅ Save")
    assert book.tabs["Notes"].get_all_values()[1][-1] == "gusty landing"


def test_missing_remarks_tab_reported(pilot, book):
    del book.tabs["Remarks"]
    pilot.send(FLIGHT)
    assert "no tab named 'Remarks'" in pilot.screen


def test_stranger(book):
    p = Pilot(Chat(), uid=999)
    p.send(FLIGHT)
    assert p.screen == "Not authorised."