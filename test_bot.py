import asyncio
import json
import types
from datetime import date

import pytest

import bot
import extract


def flight(**kw):
    f = dict(date=date(2026, 4, 3), type="A321 NEO", marking="9V-NCM", captain="KHOR YONG KOK",
             capacity="P1 U/S", **{"from": "WSSS"}, to="VVTS", dep="23:03", arr="01:06", notes="")
    f.update(kw)
    return f


# ---------- Parsing ----------
@pytest.mark.parametrize("text,expected", [("2303", "23:03"), ("23:03", "23:03"), ("0106", "01:06")])
def test_parse_time_ok(text, expected):
    assert bot.parse_time(text) == expected


@pytest.mark.parametrize("text", ["2400", "2360", "123", "ab:cd"])
def test_parse_time_rejects(text):
    with pytest.raises(ValueError):
        bot.parse_time(text)


def test_block_time_crosses_midnight():
    assert bot.minutes_between("23:03", "01:06") == 123


def test_capacity_and_airport():
    assert bot.parse_capacity("p1") == "P1 U/S"
    assert bot.parse_airport("wsss") == "WSSS"
    with pytest.raises(ValueError):
        bot.parse_capacity("P3")
    with pytest.raises(ValueError):
        bot.parse_airport("SIN")


def test_backfill_date_needs_year():
    assert bot.parse_backfill_date("3/4", 2019) == date(2019, 4, 3)
    with pytest.raises(ValueError):
        bot.parse_backfill_date("3/4", None)


# ---------- Writing into the month tab ----------
def test_writes_first_empty_row(book):
    ok, msg = bot.write_flight(flight())
    assert ok, msg
    rows = book.tabs["APR 26"].get_all_values()
    assert rows[4][1] == "2026-04-03"              # sheet row 5 = first flight row
    assert rows[4][8:10] == ["23:03", "01:06"]


def test_second_flight_goes_to_next_row(book):
    bot.write_flight(flight())
    bot.write_flight(flight(**{"from": "VVTS"}, to="WSSS", dep="02:08", arr="04:06"))
    rows = book.tabs["APR 26"].get_all_values()
    assert rows[5][6] == "VVTS"


def test_never_touches_formula_columns(book):
    bot.write_flight(flight())
    row = book.tabs["APR 26"].get_all_values()[4]
    assert row[10:] == [""] * (len(row) - 10)      # K onwards untouched


def test_duplicate_blocked(book):
    bot.write_flight(flight())
    ok, msg = bot.write_flight(flight())
    assert not ok and "Already logged" in msg


def test_missing_month_goes_to_pending(book):
    ok, msg = bot.write_flight(flight(date=date(2026, 5, 1)))
    assert not ok and "No MAY 26 tab" in msg
    assert len(book.tabs["Pending"].get_all_values()) == 2   # header + 1 flight


def test_full_tab_goes_to_pending_not_totals_row(book):
    for i in range(3):
        bot.write_flight(flight(dep=f"0{i}:00", arr=f"0{i}:30"))
    ok, msg = bot.write_flight(flight(dep="05:00", arr="06:00"))
    assert not ok and "full" in msg
    assert book.tabs["APR 26"].get_all_values()[7][8] == "TOTAL CARRIED FORWARD"


def test_retry_after_tab_added(book):
    bot.write_flight(flight(date=date(2026, 5, 1)))
    book.add_month("MAY 26")
    assert "Written: 1" in bot.retry_pending()
    assert book.tabs["MAY 26"].get_all_values()[4][1] == "2026-05-01"


def test_tab_name_tolerates_case_and_spaces(book):
    book.tabs["Jun 26 "] = book.tabs.pop("APR 26")
    book.tabs["Jun 26 "].title = "Jun 26 "
    ok, msg = bot.write_flight(flight(date=date(2026, 6, 2)))
    assert ok, msg


def test_second_page_in_same_month(book):
    book.add_month("APR 26", pages=2, flight_rows=2)
    for i in range(3):
        ok, _ = bot.write_flight(flight(dep=f"0{i}:00", arr=f"0{i}:30"))
        assert ok
    rows = book.tabs["APR 26"].get_all_values()
    # page 1 flights at rows 5-6, carried forward row 7, page 2 headers 8-10, flights 11-12
    assert rows[6][8] == "TOTAL CARRIED FORWARD"
    assert rows[10][1] == "2026-04-03" and rows[7][1] == ""


def test_duplicate_found_on_earlier_page(book):
    book.add_month("APR 26", pages=2, flight_rows=1)
    bot.write_flight(flight())
    ok, msg = bot.write_flight(flight())
    assert not ok and "Already logged" in msg


def test_unrecognised_layout_goes_to_pending(book):
    book.tabs["APR 26"].rows = [["random"], ["sheet"]]
    ok, msg = bot.write_flight(flight())
    assert not ok and "no flight rows found" in msg


# ---------- Backfill checks ----------
RAW = {"date": "3/4", "aircraft_type": "A321 NEO", "marking": "9V-NCM", "captain": "Khor",
       "capacity": "P1 U/S", "from": "WSSS", "to": "VVTS", "departure": "23:03",
       "arrival": "01:06", "day_in_charge": "2:03", "day_second": None,
       "night_in_charge": None, "night_second": None, "remarks": "TR474", "unclear_fields": []}
TYPES = {"9V-NCM": "A321 NEO"}


def test_clean_row_passes():
    _, problems = bot.check_row(RAW, 2019, TYPES)
    assert problems == []


def test_misread_digit_caught():
    _, problems = bot.check_row(dict(RAW, arrival="01:08"), 2019, TYPES)
    assert any("≠" in p for p in problems)


def test_unknown_tail_and_unsure_flagged():
    _, problems = bot.check_row(dict(RAW, marking="9V-XXX", unclear_fields=["captain"]), 2019, TYPES)
    assert any("not in" in p for p in problems) and any("unsure" in p for p in problems)


def test_page_totals():
    page = {"rows": [RAW, dict(RAW, departure="02:00", arrival="03:30", day_in_charge="1:30")],
            "page_totals": {"day_in_charge": "3:33", "day_second": None,
                            "night_in_charge": None, "night_second": None}}
    assert bot.check_page_totals(page) == []
    page["page_totals"]["day_in_charge"] = "3:35"
    assert bot.check_page_totals(page)


def test_stage_and_commit(book):
    book.add_month("APR 19")
    page = {"year_on_page": None, "rows": [RAW],
            "page_totals": {"day_in_charge": "2:03", "day_second": None,
                            "night_in_charge": None, "night_second": None}}
    summary = bot.stage_page(page, "2019", "batch1")
    assert "Page totals match" in summary
    staged = book.tabs["Backfill"].get_all_values()[1]
    assert staged[-1] == "OK"

    assert "WRITTEN: 1" in bot.commit_backfill()
    assert book.tabs["APR 19"].get_all_values()[4][1] == "2019-04-03"
    assert "No rows" in bot.commit_backfill()          # already written, not repeated


def test_commit_rechecks_edited_row(book):
    book.add_month("APR 19")
    page = {"year_on_page": None, "rows": [RAW],
            "page_totals": {"day_in_charge": "2:03", "day_second": None,
                            "night_in_charge": None, "night_second": None}}
    bot.stage_page(page, "2019", "batch3")
    staged = book.tabs["Backfill"]
    staged.rows[1][bot.BACKFILL_HEADER.index("Arr")] = "01:20"   # reviewer typo
    bot.commit_backfill()
    assert staged.rows[1][-1].startswith("REVIEW: written time")
    assert book.tabs["APR 19"].get_all_values()[4][1] == ""   # nothing written


def test_page_without_total_needs_review(book):
    page = {"year_on_page": "2019", "rows": [RAW],
            "page_totals": dict.fromkeys(["day_in_charge", "day_second",
                                          "night_in_charge", "night_second"])}
    bot.stage_page(page, "", "batch2")
    assert book.tabs["Backfill"].get_all_values()[1][-1] == "REVIEW"


# ---------- Access (ALLOWED_USERS) ----------
class Sent:
    """A message the bot sent; edits replace its text, like Telegram."""
    def __init__(self, owner, text, kw):
        self.owner, self.text, self.kw = owner, text, kw

    async def edit_text(self, text, **kw):
        self.text, self.kw = text, {**self.kw, **kw}
        self.owner.replies[self.owner.sent.index(self)] = text


class Msg:
    def __init__(self):
        self.replies, self.sent = [], []

    async def reply_text(self, text, **kw):
        m = Sent(self, text, kw)
        self.replies.append(text)
        self.sent.append(m)
        return m


def _update(uid):
    return types.SimpleNamespace(effective_user=types.SimpleNamespace(id=uid), message=Msg())


def test_allowed_users_parsed_from_env():
    assert bot.ALLOWED_USERS == {111, 222}          # spaces after commas are fine


def test_only_listed_ids_allowed():
    assert bot.allowed(_update(111)) and bot.allowed(_update(222))
    assert not bot.allowed(_update(999))


def test_start_shows_id_to_strangers():
    u = _update(999)
    asyncio.run(bot.start(u, None))
    assert "999" in u.message.replies[0] and "don't have access" in u.message.replies[0]


def test_stranger_cannot_log():
    u = _update(999)
    u.message.text = "/log anything"
    asyncio.run(bot.log_cmd(u, types.SimpleNamespace(user_data={})))
    assert u.message.replies == ["Not authorised."]


# ---------- Model call (faked) ----------
def test_read_page_parses_model_json(monkeypatch):
    payload = {"year_on_page": "2019", "rows": [RAW], "page_totals": {}}
    reply = types.SimpleNamespace(choices=[types.SimpleNamespace(
        message=types.SimpleNamespace(content=json.dumps(payload), refusal=None))])
    fake = types.SimpleNamespace(chat=types.SimpleNamespace(
        completions=types.SimpleNamespace(create=lambda **kw: reply)))
    monkeypatch.setattr(extract, "_get_client", lambda: fake)
    assert extract.read_page(b"img")["rows"][0]["marking"] == "9V-NCM"


# ---------- Stateless confirm (works on serverless) ----------
LOG_TEXT = "/log 3-Apr-26 | 9V-NCM | KHOR YONG KOK | P1 U/S | WSSS | VVTS | 2303 | 0106"


class FakeQuery:
    def __init__(self, data, original_text):
        self.data = data
        original = types.SimpleNamespace(text=original_text) if original_text else None
        self.message = types.SimpleNamespace(text="summary", reply_to_message=original)
        self.edits = []

    async def answer(self):
        pass

    async def edit_message_text(self, text, **kw):
        self.edits.append(text)


def _callback(uid, data, original_text):
    q = FakeQuery(data, original_text)
    return types.SimpleNamespace(effective_user=types.SimpleNamespace(id=uid), callback_query=q), q


def test_log_shows_placeholder_then_summary(book):
    u = _update(111)
    u.message.text = LOG_TEXT
    asyncio.run(bot.log_cmd(u, None))
    reply = u.message.sent[0]
    assert len(u.message.sent) == 1                       # one bubble, edited in place
    assert reply.kw["do_quote"] is True                   # quoted, so ✅ can read it back
    assert "Block time: 2:03" in reply.text and reply.kw["reply_markup"] is bot.CONFIRM_BUTTONS


def test_log_input_error_replaces_placeholder(book):
    u = _update(111)
    u.message.text = "/log 3-Apr-26 | 9V-NCM | X | P2 | WSSS | VVTS | 2460 | 0106"
    asyncio.run(bot.log_cmd(u, None))
    assert u.message.replies == ["Can't read time '2460'. Use HHMM in UTC, e.g. 2303."]


def test_log_missing_remarks_tab_is_reported(book):
    del book.tabs["Remarks"]
    u = _update(111)
    u.message.text = LOG_TEXT
    asyncio.run(bot.log_cmd(u, None))
    assert "no tab named 'Remarks'" in u.message.replies[0]


def test_error_handler_replies(book):
    sent = []

    async def reply_text(text, **kw):
        sent.append(text)

    class FakeUpdate(bot.Update):
        @property
        def effective_message(self):
            return types.SimpleNamespace(reply_text=reply_text)

    asyncio.run(bot.on_error(FakeUpdate(update_id=1), types.SimpleNamespace(error=RuntimeError("boom"))))
    assert "Something went wrong" in sent[0] and "boom" in sent[0]


def test_confirm_reads_flight_from_quoted_message(book):
    upd, q = _callback(111, "ok", LOG_TEXT)
    asyncio.run(bot.on_button(upd, None))
    assert "Logged in APR 26" in q.edits[-1]
    assert book.tabs["APR 26"].get_all_values()[4][1] == "2026-04-03"


def test_confirm_twice_does_not_duplicate(book):
    for _ in range(2):
        upd, q = _callback(111, "ok", LOG_TEXT)
        asyncio.run(bot.on_button(upd, None))
    assert "Already logged" in q.edits[-1]
    assert book.tabs["APR 26"].get_all_values()[5][1] == ""


def test_cancel_writes_nothing(book):
    upd, q = _callback(111, "no", LOG_TEXT)
    asyncio.run(bot.on_button(upd, None))
    assert q.edits == ["Cancelled."]
    assert book.tabs["APR 26"].get_all_values()[4][1] == ""


def test_confirm_without_original_message(book):
    upd, q = _callback(111, "ok", None)
    asyncio.run(bot.on_button(upd, None))
    assert "send it again" in q.edits[-1]


def test_stranger_button_ignored(book):
    upd, q = _callback(999, "ok", LOG_TEXT)
    asyncio.run(bot.on_button(upd, None))
    assert q.edits == [] and book.tabs["APR 26"].get_all_values()[4][1] == ""


@pytest.mark.parametrize("raw", [
    "1AbCdEf_GhI-jkl",
    "https://docs.google.com/spreadsheets/d/1AbCdEf_GhI-jkl/edit#gid=0",
    "https://docs.google.com/spreadsheets/d/1AbCdEf_GhI-jkl/edit?usp=sharing",
    "1AbCdEf_GhI-jkl/edit",
    ' "1AbCdEf_GhI-jkl" ',
])
def test_clean_sheet_id(raw):
    assert bot.clean_sheet_id(raw) == "1AbCdEf_GhI-jkl"