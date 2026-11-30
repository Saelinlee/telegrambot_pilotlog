import asyncio
import json
import types
from datetime import date

import pytest

import bot
import extract
from conftest import month_block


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


# ---------- Writing into the month block ----------
def test_writes_first_empty_row(book):
    ok, msg = bot.write_flight(flight())
    assert ok, msg
    rows = book.tabs["Masterfile"].get_all_values()
    assert rows[4][1] == "2026-04-03"              # sheet row 5 = first flight row
    assert rows[4][8:10] == ["23:03", "01:06"]


def test_second_flight_goes_to_next_row(book):
    bot.write_flight(flight())
    bot.write_flight(flight(**{"from": "VVTS"}, to="WSSS", dep="02:08", arr="04:06"))
    rows = book.tabs["Masterfile"].get_all_values()
    assert rows[5][6] == "VVTS"


def test_never_touches_formula_columns(book):
    bot.write_flight(flight())
    row = book.tabs["Masterfile"].get_all_values()[4]
    assert row[10:] == [""] * (len(row) - 10)      # K onwards untouched


def test_duplicate_blocked(book):
    bot.write_flight(flight())
    ok, msg = bot.write_flight(flight())
    assert not ok and "Already logged" in msg


def test_missing_month_goes_to_pending(book):
    ok, msg = bot.write_flight(flight(date=date(2026, 5, 1)))
    assert not ok and "No MAY 26 block" in msg
    assert len(book.tabs["Pending"].get_all_values()) == 2   # header + 1 flight


def test_full_block_goes_to_pending_not_totals_row(book):
    for i in range(3):
        bot.write_flight(flight(dep=f"0{i}:00", arr=f"0{i}:30"))
    ok, msg = bot.write_flight(flight(dep="05:00", arr="06:00"))
    assert not ok and "full" in msg
    assert book.tabs["Masterfile"].get_all_values()[7][8] == "TOTAL CARRIED FORWARD"


def test_retry_after_block_added(book):
    bot.write_flight(flight(date=date(2026, 5, 1)))
    book.tabs["Masterfile"].rows += month_block("MAY 26")
    assert "Written: 1" in bot.retry_pending()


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
    book.tabs["Masterfile"].rows = [[""] * 15] + month_block("APR 19")
    page = {"year_on_page": None, "rows": [RAW],
            "page_totals": {"day_in_charge": "2:03", "day_second": None,
                            "night_in_charge": None, "night_second": None}}
    summary = bot.stage_page(page, "2019", "batch1")
    assert "Page totals match" in summary
    staged = book.tabs["Backfill"].get_all_values()[1]
    assert staged[-1] == "OK"

    assert "WRITTEN: 1" in bot.commit_backfill()
    assert book.tabs["Masterfile"].get_all_values()[4][1] == "2019-04-03"
    assert "No rows" in bot.commit_backfill()          # already written, not repeated


def test_commit_rechecks_edited_row(book):
    book.tabs["Masterfile"].rows = [[""] * 15] + month_block("APR 19")
    page = {"year_on_page": None, "rows": [RAW],
            "page_totals": {"day_in_charge": "2:03", "day_second": None,
                            "night_in_charge": None, "night_second": None}}
    bot.stage_page(page, "2019", "batch3")
    staged = book.tabs["Backfill"]
    staged.rows[1][bot.BACKFILL_HEADER.index("Arr")] = "01:20"   # reviewer typo
    bot.commit_backfill()
    assert staged.rows[1][-1].startswith("REVIEW: written time")
    assert book.tabs["Masterfile"].get_all_values()[4][1] == ""   # nothing written


def test_page_without_total_needs_review(book):
    page = {"year_on_page": "2019", "rows": [RAW],
            "page_totals": dict.fromkeys(["day_in_charge", "day_second",
                                          "night_in_charge", "night_second"])}
    bot.stage_page(page, "", "batch2")
    assert book.tabs["Backfill"].get_all_values()[1][-1] == "REVIEW"


# ---------- Users tab ----------
class Msg:
    def __init__(self):
        self.replies = []

    async def reply_text(self, text, **kw):
        self.replies.append(text)


def _update(uid, name="Test"):
    return types.SimpleNamespace(
        effective_user=types.SimpleNamespace(id=uid, first_name=name, last_name=None, username=None),
        message=Msg())


def _ctx(*args):
    return types.SimpleNamespace(args=list(args))


def run(coro):
    return asyncio.run(coro)


def test_users_tab_controls_access(book):
    assert bot.load_users() == {111: "owner", 222: "user"}   # non-numbers skipped
    assert run(bot.allowed(_update(111))) and run(bot.allowed(_update(222)))
    assert not run(bot.allowed(_update(999)))


def test_first_start_becomes_owner(book):
    del book.tabs["Users"]
    first, second = _update(111, "Saelin"), _update(222, "Stranger")
    run(bot.start(first, None))
    run(bot.start(second, None))
    assert "owner" in first.message.replies[0]
    assert "not on the list" in second.message.replies[0]
    assert bot.load_users() == {111: "owner"}       # only one owner, stranger not added


def test_owner_adds_and_removes(book):
    owner = _update(111)
    run(bot.add_cmd(owner, _ctx("444", "New", "pilot")))
    assert bot.load_users()[444] == "user"
    run(bot.remove_cmd(owner, _ctx("444")))
    assert 444 not in bot.load_users()


def test_non_owner_cannot_add(book):
    user = _update(222)
    run(bot.add_cmd(user, _ctx("444")))
    assert "Only the owner" in user.message.replies[0]
    assert 444 not in bot.load_users()


def test_owner_cannot_remove_self(book):
    owner = _update(111)
    run(bot.remove_cmd(owner, _ctx("111")))
    assert bot.load_users()[111] == "owner"


# ---------- Model call (faked) ----------
def test_read_page_parses_model_json(monkeypatch):
    payload = {"year_on_page": "2019", "rows": [RAW], "page_totals": {}}
    reply = types.SimpleNamespace(choices=[types.SimpleNamespace(
        message=types.SimpleNamespace(content=json.dumps(payload), refusal=None))])
    fake = types.SimpleNamespace(chat=types.SimpleNamespace(
        completions=types.SimpleNamespace(create=lambda **kw: reply)))
    monkeypatch.setattr(extract, "_get_client", lambda: fake)
    assert extract.read_page(b"img")["rows"][0]["marking"] == "9V-NCM"
