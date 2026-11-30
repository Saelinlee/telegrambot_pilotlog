"""The fill-in card: tap through a whole flight with fake Telegram objects."""
import asyncio
import itertools
import json
import types
from datetime import datetime, timezone

import pytest

import bot

_ids = itertools.count(100)


class Chat:
    """Records what the bot shows: messages by id, current text and buttons."""
    def __init__(self):
        self.msgs, self.deleted, self.alerts = {}, [], []

    def post(self, text, markup=None):
        mid = next(_ids)
        self.msgs[mid] = {"text": text, "markup": markup}

        async def edit_text(t, reply_markup=None, **kw):
            self.msgs[mid] = {"text": t, "markup": reply_markup}
        return types.SimpleNamespace(message_id=mid, edit_text=edit_text)

    def buttons(self, mid):
        m = self.msgs[mid]["markup"]
        return [b.text for row in m.inline_keyboard for b in row] if m else []

    def data_for(self, mid, label_start):
        for row in self.msgs[mid]["markup"].inline_keyboard:
            for b in row:
                if b.text.startswith(label_start):
                    return b.callback_data
        raise AssertionError(f"no button {label_start!r} in {self.buttons(mid)}")

    @property
    def last(self):
        return max(k for k in self.msgs if k not in self.deleted)


class Pilot:
    def __init__(self, chat, uid=111):
        self.chat, self.uid = chat, uid
        async def delete_message(chat_id, mid):
            chat.deleted.append(mid)
        async def send_chat_action(*a, **k):
            pass
        self.ctx = types.SimpleNamespace(bot=types.SimpleNamespace(
            delete_message=delete_message, send_chat_action=send_chat_action))

    def _message(self, text):
        chat = self.chat
        async def reply_text(t, reply_markup=None, **kw):
            return chat.post(t, reply_markup)
        return types.SimpleNamespace(text=text, reply_text=reply_text)

    def _update(self, message=None, query=None):
        return types.SimpleNamespace(effective_user=types.SimpleNamespace(id=self.uid),
                                     effective_chat=types.SimpleNamespace(id=1),
                                     message=message, effective_message=message or query.message,
                                     callback_query=query)

    def send(self, text):
        m = self._message(text)
        handler = bot.log_cmd if text.startswith("/log") else bot.form_text
        asyncio.run(handler(self._update(message=m), self.ctx))

    def tap(self, label_start, mid=None):
        chat = self.chat
        mid = mid or chat.last
        data = chat.data_for(mid, label_start)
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
    def card(self):
        return self.chat.msgs[self.chat.last]["text"]


@pytest.fixture
def pilot(book):
    return Pilot(Chat())


def fill_first_flight(p):
    p.send("/log")
    p.tap("📅 Date"); p.tap("⌨️ Type a date"); p.send("3-Apr-26")
    p.tap("🛩 Tail"); p.tap("9V-NCM")                      # no recents yet: full list shown
    p.tap("👨‍✈️ Captain"); p.send("khor   yong kok")          # first time: typed
    p.tap("🎖 Capacity"); p.tap("P1 U/S")
    p.tap("🛫 Route"); p.send("wsss-vvts")
    p.tap("🕐 Times"); p.send("2303 106")


def test_full_flight_by_taps_and_typing(pilot, book):
    fill_first_flight(pilot)
    card = pilot.card
    assert "03-Apr-26" in card and "9V-NCM (A321 NEO)" in card and "KHOR YONG KOK" in card
    assert "WSSS → VVTS" in card and "23:03 → 01:06   (block 2:03)" in card
    assert "✅ Save" in pilot.chat.buttons(pilot.chat.last)
    pilot.tap("✅ Save")
    assert "Logged in APR 26, row 5" in pilot.card and "✅ Saved" in pilot.card
    row = book.tabs["APR 26"].get_all_values()[4]
    assert row[1:10] == ["2026-04-03", "A321 NEO", "9V-NCM", "KHOR YONG KOK", "P1 U/S",
                         "WSSS", "VVTS", "23:03", "01:06"]


def test_save_hidden_until_complete(pilot):
    pilot.send("/log")
    assert "✅ Save" not in pilot.chat.buttons(pilot.chat.last)
    assert "❌ Cancel" in pilot.chat.buttons(pilot.chat.last)


def test_next_sector_prefills_return_leg(pilot, book):
    fill_first_flight(pilot)
    pilot.tap("✅ Save")
    pilot.tap("➕ Next sector")
    card = pilot.card
    # Arrived 01:06 the next day UTC, so the return leg defaults to 4-Apr
    assert "04-Apr-26" in card and "9V-NCM" in card and "KHOR YONG KOK" in card and "VVTS → WSSS" in card
    pilot.tap("🎖 Capacity"); pilot.tap("P2")
    pilot.tap("🕐 Times"); pilot.send("02:08 04:06")
    pilot.tap("✅ Save")
    assert "Logged in APR 26, row 6" in pilot.card


def test_recent_choices_offered_next_time(pilot):
    fill_first_flight(pilot)
    pilot.tap("✅ Save")
    pilot.tap("✈️ New flight")
    pilot.tap("🛩 Tail")
    assert "9V-NCM" in pilot.chat.buttons(pilot.chat.last)     # recent tail as a button
    pilot.tap("⬅ Back")
    pilot.tap("👨‍✈️ Captain")
    assert "Khor Yong Kok" in pilot.chat.buttons(pilot.chat.last)
    pilot.tap("Khor Yong Kok")
    assert "KHOR YONG KOK" in pilot.card
    pilot.tap("🛫 Route")
    assert "↩ VVTS → WSSS" in pilot.chat.buttons(pilot.chat.last)


def test_today_button_uses_utc(pilot):
    pilot.send("/log")
    pilot.tap("📅 Date"); pilot.tap("Today")
    assert datetime.now(timezone.utc).strftime("%d-%b-%y") in pilot.card


def test_bad_typed_value_keeps_asking(pilot):
    pilot.send("/log")
    pilot.tap("🕐 Times")
    pilot.send("2460 0100")
    assert "⚠️" in pilot.card and "2460" in pilot.card
    pilot.send("2300 0100")
    assert "23:00 → 01:00" in pilot.card


def test_typed_tail_shortcut_and_unknown_tail(pilot):
    pilot.send("/log")
    pilot.tap("🛩 Tail"); pilot.tap("⌨️ Type")
    pilot.send("9V-XXX")
    assert "isn't in the Remarks tab" in pilot.card
    pilot.send("ncm")                        # short form of 9V-NCM
    assert "9V-NCM (A321 NEO)" in pilot.card


def test_old_card_buttons_rejected(pilot):
    pilot.send("/log")
    first = pilot.chat.last
    pilot.send("/log")                       # a new card replaces the first
    assert first in pilot.chat.deleted
    pilot.chat.deleted.remove(first)         # pretend the delete failed and it's still visible
    pilot.tap("🎖 Capacity", mid=first)
    assert "out of date" in pilot.chat.alerts[-1]


def test_cancel_clears_draft(pilot):
    pilot.send("/log")
    pilot.tap("🎖 Capacity"); pilot.tap("P2")
    pilot.tap("❌ Cancel")
    assert "Cancelled" in pilot.card
    assert bot.load_draft(111)[1]["f"]["capacity"] == ""


def test_duplicate_save_is_refused(pilot, book):
    fill_first_flight(pilot)
    pilot.tap("✅ Save")
    pilot.tap("✈️ New flight")              # same flight again, now using the recent buttons
    pilot.tap("📅 Date"); pilot.tap("⌨️ Type a date"); pilot.send("3-Apr-26")
    pilot.tap("🛩 Tail"); pilot.tap("9V-NCM")
    pilot.tap("👨‍✈️ Captain"); pilot.tap("Khor Yong Kok")
    pilot.tap("🎖 Capacity"); pilot.tap("P1 U/S")
    pilot.tap("🛫 Route"); pilot.tap("⌨️ Type route"); pilot.send("WSSS VVTS")
    pilot.tap("🕐 Times"); pilot.send("2303 0106")
    pilot.tap("✅ Save")
    assert "Already logged" in pilot.card
    assert book.tabs["APR 26"].get_all_values()[5][1] == ""


def test_stranger_cannot_use_card(book):
    p = Pilot(Chat(), uid=999)
    p.send("/log")
    assert p.card == "Not authorised."


def test_drafts_tab_holds_one_row_per_pilot(pilot, book):
    fill_first_flight(pilot)
    rows = book.tabs["Drafts"].get_all_values()
    assert len(rows) == 2 and rows[1][0] == "111"
    json.loads(rows[1][1])


def test_one_line_log_still_works(pilot):
    pilot.send("/log 3-Apr-26 | 9V-NCM | KHOR | P2 | WSSS | VVTS | 0530 | 0827")
    assert "Block time: 2:57" in pilot.card