"""
Pilot logbook Telegram bot -> Google Sheets.

One tab per month, named like "APR 26", in the paper logbook layout.

1. /log: opens the flight's month tab and fills the first empty flight row (columns B:J only).
   Flight rows are the rows between a header row containing "IN CHARGE" and the next
   "TOTAL CARRIED FORWARD" row, so a tab can hold one or several printed pages.
   The sheet's own formulas in K:N calculate day/night hours and totals.

2. Backfill: send a photo of an old paper logbook page. A vision model transcribes it, the bot
   checks every row, and the results go to a 'Backfill' review tab. Rows marked OK are written
   into the month tabs with /commit.

Message format:
/log date | marking | captain | capacity | from | to | dep | arr | notes (optional)
/log 3-Apr-26 | 9V-NCM | KHOR YONG KOK | P1 U/S | WSSS | VVTS | 2303 | 0106 | Gusty on landing
"""

import asyncio
import contextlib
import json
import logging
import os
import re
import time
from datetime import date, datetime, timedelta, timezone

import gspread
from dotenv import load_dotenv
from gspread.utils import rowcol_to_a1
from telegram import (Bot, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton,
                      ReplyKeyboardMarkup, Update)
from telegram.constants import ChatAction
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler, ContextTypes,
                          MessageHandler, filters)

# ---------- Settings (read from the .env file next to this script) ----------
load_dotenv()

import extract  # noqa: E402  (imported after load_dotenv so it sees OPENAI_API_KEY)

BOT_TOKEN = os.environ["BOT_TOKEN"]                        # from BotFather

def clean_sheet_id(raw: str) -> str:
    """Accept the bare ID or the whole sheet URL: '.../spreadsheets/d/<ID>/edit#gid=0' -> '<ID>'."""
    raw = raw.strip().strip('"').strip("'").strip()
    m = re.search(r"/spreadsheets/d/([A-Za-z0-9_-]+)", raw)
    return m.group(1) if m else raw.split("/")[0].split("?")[0].split("#")[0]


SHEET_ID = clean_sheet_id(os.environ["SHEET_ID"])          # the ID, or the whole sheet URL
# Path to the service-account key file (relative to this script, or absolute),
# or the key's JSON content itself (for hosts where you can't upload a file).
GOOGLE_CREDS = os.environ.get("GOOGLE_CREDS", "service_account.json").strip()
HERE = os.path.dirname(os.path.abspath(__file__))

# Telegram number IDs allowed to use the bot, comma-separated. Empty = nobody.
ALLOWED_USERS = {int(x) for x in os.environ.get("ALLOWED_USERS", "").replace(" ", "").split(",")
                 if x.lstrip("-").isdigit()}
AIRCRAFT_TAB = "Remarks"    # column A = type, column B = marking
PENDING_TAB = "Pending"     # flights waiting for their month tab (not printed)
NOTES_TAB = "Notes"         # personal notes (not printed)
BACKFILL_TAB = "Backfill"   # transcribed paper pages waiting for review (not printed)

# Month tabs: columns B..J = date, type, marking, captain, capacity, from, to, dep, arr
DATE_COL, FROM_COL, TO_COL, DEP_COL = 1, 6, 7, 8
TOTALS_COL = 8              # column I holds "TOTAL CARRIED FORWARD"
HEADER_MARK = "IN CHARGE"   # text in the last header row, just above the first flight row

PENDING_HEADER = ["Date", "Type", "Marking", "Captain", "Capacity", "From", "To", "Dep", "Arr"]
NOTES_HEADER = ["Logged at (UTC)", "Date", "From", "To", "Dep", "Marking", "Note"]
BACKFILL_HEADER = ["Batch", "Page row", "Date", "Type", "Marking", "Captain", "Capacity",
                   "From", "To", "Dep", "Arr", "Day P1", "Day P2", "Night P1", "Night P2",
                   "Remarks", "Check", "Status"]
TIME_COLS = [("day_in_charge", "Day P1"), ("day_second", "Day P2"),
             ("night_in_charge", "Night P1"), ("night_second", "Night P2")]

USAGE = (
    "✈️ Tap Log flight (or send /log) and fill in the card. All times UTC.\n\n"
    "Shortcut, all in one message:\n"
    "/log date | marking | captain | capacity | from | to | dep | arr | notes\n\n"
    "Example:\n"
    "/log 3-Apr-26 | 9V-NCM | KHOR YONG KOK | P1 U/S | WSSS | VVTS | 2303 | 0106 | Gusty on landing\n\n"
    "/retry  - write flights waiting in Pending (after adding a new month tab)\n\n"
    "Backfill old paper pages:\n"
    "Send a page photo as a File (not a compressed photo), with the year as the caption, "
    "e.g. 2019. Check the Backfill tab, then send /commit."
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
def google_client() -> gspread.Client:
    if GOOGLE_CREDS.startswith("{"):
        # strict=False accepts the key even if a host turned its "\n" escapes into real line breaks
        return gspread.service_account_from_dict(json.loads(GOOGLE_CREDS, strict=False))
    path = GOOGLE_CREDS if os.path.isabs(GOOGLE_CREDS) else os.path.join(HERE, GOOGLE_CREDS)
    if not os.path.exists(path):
        raise SystemExit(f"Google key file not found: {path}. Check GOOGLE_CREDS in .env.")
    return gspread.service_account(filename=path)


gc = google_client()
book = gc.open_by_key(SHEET_ID)


# ---------- Parsing ----------
def parse_date(s: str) -> date:
    for fmt in ("%d-%b-%y", "%d-%b-%Y", "%d %b %y", "%d %b %Y", "%d/%m/%y", "%d/%m/%Y",
                "%d.%m.%y", "%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s.strip(), fmt).date()
        except ValueError:
            pass
    raise ValueError(f"Can't read date '{s}'. Use e.g. 3-Apr-26.")


def parse_time(s: str) -> str:
    t = s.replace(":", "").replace(".", "").strip()
    if not re.fullmatch(r"\d{4}", t) or int(t[:2]) > 23 or int(t[2:]) > 59:
        raise ValueError(f"Can't read time '{s}'. Use HHMM in UTC, e.g. 2303.")
    return f"{t[:2]}:{t[2:]}"


def parse_capacity(s: str) -> str:
    c = s.strip().upper()
    if c in ("P1", "P1 U/S", "P1U/S"):
        return "P1 U/S"
    if c == "P2":
        return "P2"
    raise ValueError(f"Capacity '{s}' must be P1 U/S or P2.")


def parse_airport(s: str) -> str:
    a = s.strip().upper()
    if not re.fullmatch(r"[A-Z]{4}", a):
        raise ValueError(f"Airport '{s}' must be a 4-letter ICAO code.")
    return a


def minutes_between(dep: str, arr: str) -> int:
    d = int(dep[:2]) * 60 + int(dep[3:])
    a = int(arr[:2]) * 60 + int(arr[3:])
    return (a - d) % 1440


def parse_duration(s: str) -> int:
    """'2:03', '2.03' or '203' -> minutes."""
    m = re.fullmatch(r"(\d{1,3})[:.](\d{2})", s.strip()) or re.fullmatch(r"(\d{1,2})(\d{2})", s.strip())
    if not m or int(m.group(2)) > 59:
        raise ValueError(f"Can't read duration '{s}'.")
    return int(m.group(1)) * 60 + int(m.group(2))


def fmt_minutes(m: int) -> str:
    return f"{m // 60}:{m % 60:02d}"


def find_year(text) -> int | None:
    if not text:
        return None
    m = re.search(r"\b(19|20)\d{2}\b", str(text))
    if m:
        return int(m.group(0))
    m = re.fullmatch(r"\s*'?(\d{2})\s*", str(text))
    return 2000 + int(m.group(1)) if m else None


def parse_backfill_date(s: str, year: int | None) -> date:
    """Paper pages often write dates without the year (3/4, 03 Apr)."""
    s = s.strip()
    try:
        return parse_date(s)
    except ValueError:
        pass
    if year is None:
        raise ValueError(f"Date '{s}' has no year. Add the year as the photo caption.")
    for sep, fmt in (("/", "%d/%m/%Y"), ("-", "%d-%b-%Y"), (" ", "%d %b %Y"), ("-", "%d-%m-%Y")):
        try:
            return datetime.strptime(f"{s}{sep}{year}", fmt).date()
        except ValueError:
            pass
    raise ValueError(f"Can't read date '{s}'.")


# ---------- Sheet helpers ----------
def get_or_create(name: str, header: list) -> gspread.Worksheet:
    try:
        return book.worksheet(name)
    except gspread.WorksheetNotFound:
        ws = book.add_worksheet(title=name, rows=500, cols=len(header))
        ws.append_row(header)
        return ws


def aircraft_map() -> dict:
    """Marking -> type, from the Remarks tab."""
    return {r[1].strip().upper(): r[0].strip()
            for r in book.worksheet(AIRCRAFT_TAB).get_all_values()[1:]
            if len(r) > 1 and r[1].strip()}


def lookup_type(marking: str):
    return aircraft_map().get(marking)


def cell(row: list, i: int) -> str:
    return row[i].strip() if i < len(row) else ""


def month_label(d: date) -> str:
    return d.strftime("%b %y").upper()          # 2026-04-03 -> "APR 26"


def norm_title(t: str) -> str:
    return re.sub(r"[\s\-_]+", " ", t.strip()).upper()


def month_tab(label: str):
    """The tab for this month, tolerating case and stray spaces ("Apr 26 ", "APR-26")."""
    return next((ws for ws in book.worksheets() if norm_title(ws.title) == label), None)


def flight_rows(data: list) -> list:
    """0-based indexes of flight rows: after an 'IN CHARGE' header row, before 'TOTAL CARRIED'."""
    rows, inside = [], False
    for i, r in enumerate(data):
        if any(c.strip().upper() == HEADER_MARK for c in r):
            inside = True
        elif cell(r, TOTALS_COL).upper().startswith("TOTAL CARRIED"):
            inside = False
        elif inside:
            rows.append(i)
    return rows


def find_slot(ws: gspread.Worksheet, f: dict):
    """Return (row_number, message). row_number is None when nothing should be written."""
    label = ws.title.strip()
    data = ws.get_all_values()
    rows = flight_rows(data)
    if not rows:
        return None, (f"{label}: no flight rows found (expected a header row with "
                      f"'{HEADER_MARK}' and a 'TOTAL CARRIED FORWARD' row in column I)")

    # Duplicate check over the whole month: same date, route and departure time
    for i in rows:
        r = data[i]
        if not cell(r, DATE_COL):
            continue
        try:
            same_day = parse_date(cell(r, DATE_COL)) == f["date"]
        except ValueError:
            same_day = False
        if (same_day and cell(r, FROM_COL).upper() == f["from"] and cell(r, TO_COL).upper() == f["to"]
                and cell(r, DEP_COL)[:5].zfill(5) == f["dep"]):
            return None, f"Already logged in {label}, row {i + 1}"

    empty = next((i for i in rows if not cell(data[i], DATE_COL)), None)
    if empty is None:
        return None, f"{label} is full"
    return empty + 1, label


def save_pending(f: dict):
    ws = get_or_create(PENDING_TAB, PENDING_HEADER)
    ws.append_row([f["date"].isoformat(), f["type"], f["marking"], f["captain"], f["capacity"],
                   f["from"], f["to"], f["dep"], f["arr"]], value_input_option="RAW")


def save_note(f: dict):
    ws = get_or_create(NOTES_TAB, NOTES_HEADER)
    ws.append_row([datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"), f["date"].isoformat(),
                   f["from"], f["to"], f["dep"], f["marking"], f["notes"]], value_input_option="RAW")


def write_flight(f: dict, save_notes: bool = True):
    """Write one flight. Returns (ok, message)."""
    label = month_label(f["date"])
    ws = month_tab(label)
    if ws is None:
        save_pending(f)
        return False, f"No {label} tab yet. Saved to Pending; add the tab, then send /retry."
    row, msg = find_slot(ws, f)
    if row is None:
        if msg.startswith("Already logged"):
            return False, msg + ". Nothing written."
        save_pending(f)
        return False, msg + ". Saved to Pending; fix the tab, then send /retry."

    ws.update(
        range_name=f"B{row}:J{row}",
        values=[[f["date"].isoformat(), f["type"], f["marking"], f["captain"], f["capacity"],
                 f["from"], f["to"], f["dep"], f["arr"]]],
        value_input_option="USER_ENTERED",   # so Sheets stores real dates and times
    )
    if save_notes and f.get("notes"):
        save_note(f)
    return True, f"Logged in {msg}, row {row}."


def retry_pending():
    ws = get_or_create(PENDING_TAB, PENDING_HEADER)
    rows = ws.get_all_values()[1:]
    if not rows:
        return "Nothing in Pending."
    ws.clear()
    ws.append_row(PENDING_HEADER)
    done = 0
    for r in rows:
        f = dict(zip(["date", "type", "marking", "captain", "capacity", "from", "to", "dep", "arr"], r))
        f["date"] = parse_date(f["date"])
        ok, _ = write_flight(f, save_notes=False)   # failures go back to Pending automatically
        done += ok
    return f"Written: {done}. Still pending: {len(rows) - done}."


# ---------- Backfill: check transcribed rows ----------
def check_row(raw: dict, year: int | None, types: dict):
    """Validate one transcribed row. Returns (values for the Backfill tab, list of problems)."""
    problems, v = [], {}

    def field(key, parser, label):
        text = (raw.get(key) or "").strip()
        if not text:
            problems.append(f"{label} missing")
            return ""
        try:
            return parser(text)
        except ValueError as e:
            problems.append(str(e))
            return text   # keep what was read so the reviewer can fix it

    d = field("date", lambda s: parse_backfill_date(s, year), "date")
    v["Date"] = d.isoformat() if isinstance(d, date) else d
    v["Marking"] = (raw.get("marking") or "").strip().upper()
    v["Type"] = types.get(v["Marking"]) or (raw.get("aircraft_type") or "").strip().upper()
    if v["Marking"] and v["Marking"] not in types:
        problems.append(f"marking {v['Marking']} not in {AIRCRAFT_TAB} tab")
    v["Captain"] = (raw.get("captain") or "").strip().upper()
    v["Capacity"] = field("capacity", parse_capacity, "capacity")
    v["From"] = field("from", parse_airport, "from")
    v["To"] = field("to", parse_airport, "to")
    v["Dep"] = field("departure", parse_time, "departure")
    v["Arr"] = field("arrival", parse_time, "arrival")
    v["Remarks"] = (raw.get("remarks") or "").strip()

    # Cross-check: hours written in the time columns must equal arrival minus departure.
    # This is what catches a misread digit that still looks like a valid time.
    written = 0
    for key, col in TIME_COLS:
        text = (raw.get(key) or "").strip()
        v[col] = text
        if text:
            try:
                written += parse_duration(text)
            except ValueError as e:
                problems.append(str(e))
    if re.fullmatch(r"\d\d:\d\d", v["Dep"]) and re.fullmatch(r"\d\d:\d\d", v["Arr"]):
        block = minutes_between(v["Dep"], v["Arr"])
        if written == 0:
            problems.append("no flight time written")
        elif abs(block - written) > 1:
            problems.append(f"written time {fmt_minutes(written)} ≠ dep–arr {fmt_minutes(block)}")

    if raw.get("unclear_fields"):
        problems.append("model unsure: " + ", ".join(raw["unclear_fields"]))
    return v, problems


def check_page_totals(page: dict) -> list:
    """Compare the sum of each time column with the page's handwritten total."""
    issues = []
    totals = page.get("page_totals") or {}
    if not any(totals.values()):
        return ["no page total to check against"]
    for key, col in TIME_COLS:
        written_total = totals.get(key)
        if not written_total:
            continue
        try:
            expected = parse_duration(written_total)
            actual = sum(parse_duration(r[key]) for r in page["rows"] if r.get(key))
        except ValueError:
            issues.append(f"{col}: couldn't read the totals")
            continue
        if expected != actual:
            issues.append(f"{col}: rows add to {fmt_minutes(actual)}, page total says {written_total}")
    return issues


def stage_page(page: dict, hint: str, batch: str) -> str:
    """Check a transcribed page and append it to the Backfill tab. Returns a summary."""
    year = find_year(hint) or find_year(page.get("year_on_page"))
    types = aircraft_map()
    page_issues = check_page_totals(page)

    out, flagged = [], []
    for i, raw in enumerate(page["rows"], start=1):
        v, problems = check_row(raw, year, types)
        # A row is only pre-approved if it passes its own checks AND the page totals match.
        status = "OK" if not problems and not page_issues else "REVIEW"
        if problems:
            flagged.append(i)
        v.update({"Batch": batch, "Page row": i, "Check": "; ".join(problems), "Status": status})
        out.append([v.get(h, "") for h in BACKFILL_HEADER])

    if out:
        get_or_create(BACKFILL_TAB, BACKFILL_HEADER).append_rows(out, value_input_option="RAW")

    lines = [f"Read {len(out)} rows → {BACKFILL_TAB} tab (batch {batch})."]
    if flagged:
        lines.append(f"⚠️ Rows to check: {', '.join(map(str, flagged))}")
    lines.append("✅ Page totals match." if not page_issues
                 else "⚠️ Page check: " + "; ".join(page_issues) + " (all rows set to REVIEW)")
    lines.append("Fix anything in the sheet, set Status to OK, then send /commit.")
    return "\n".join(lines)


def commit_backfill() -> str:
    """Write every Backfill row with Status OK into the month tabs."""
    ws = get_or_create(BACKFILL_TAB, BACKFILL_HEADER)
    data = ws.get_all_values()
    if len(data) < 2:
        return "Backfill tab is empty."
    col = {h: i for i, h in enumerate(data[0])}
    status_col = col["Status"] + 1
    updates, counts = [], {}

    for n, r in enumerate(data[1:], start=2):
        if cell(r, col["Status"]).upper() != "OK":
            continue
        try:   # re-check, because the reviewer may have edited the row
            f = {
                "date": parse_date(cell(r, col["Date"])),
                "type": cell(r, col["Type"]),
                "marking": cell(r, col["Marking"]).upper(),
                "captain": cell(r, col["Captain"]).upper(),
                "capacity": parse_capacity(cell(r, col["Capacity"])),
                "from": parse_airport(cell(r, col["From"])),
                "to": parse_airport(cell(r, col["To"])),
                "dep": parse_time(cell(r, col["Dep"])),
                "arr": parse_time(cell(r, col["Arr"])),
            }
            written = sum(parse_duration(cell(r, col[c])) for _, c in TIME_COLS if cell(r, col[c]))
            block = minutes_between(f["dep"], f["arr"])
            if abs(written - block) > 1:
                raise ValueError(f"written time {fmt_minutes(written)} ≠ dep–arr {fmt_minutes(block)}")
        except ValueError as e:
            status = f"REVIEW: {e}"
        else:
            ok, msg = write_flight(f, save_notes=False)
            status = "WRITTEN" if ok else ("DUPLICATE" if msg.startswith("Already") else "PENDING")
            time.sleep(1.5)   # stay under Google's ~60 requests/minute limit
        key = status.split(":")[0]
        counts[key] = counts.get(key, 0) + 1
        updates.append({"range": rowcol_to_a1(n, status_col), "values": [[status]]})

    if not updates:
        return "No rows with Status OK."
    ws.batch_update(updates)
    return "Done. " + ", ".join(f"{k}: {v}" for k, v in counts.items()) + \
        ("\nPENDING rows need a month tab; add it, then send /retry." if "PENDING" in counts else "")


# ---------- Telegram handlers ----------
def allowed(update: Update) -> bool:
    return update.effective_user is not None and update.effective_user.id in ALLOWED_USERS


async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if allowed(update):
        keyboard = ReplyKeyboardMarkup([[KeyboardButton(LOG_BUTTON)]], resize_keyboard=True,
                                       is_persistent=True)
        return await update.message.reply_text(f"Your Telegram ID: {uid}\n\n{USAGE}",
                                               reply_markup=keyboard)
    await update.message.reply_text(
        f"Your Telegram ID: {uid}\n\nYou don't have access yet. Send this number to the "
        f"person running the bot so they can add it to ALLOWED_USERS.")


@contextlib.asynccontextmanager
async def typing(update: Update, ctx):
    """Show "typing…" under the bot's name until the work inside the block finishes.
    Telegram clears the status after ~5 s, so it's re-sent every 4 s."""
    bot = getattr(ctx, "bot", None)
    chat = getattr(update, "effective_chat", None)
    if bot is None or chat is None:   # tests, or nothing to show it in
        yield
        return

    async def keep_typing():
        while True:
            with contextlib.suppress(Exception):
                await bot.send_chat_action(chat.id, ChatAction.TYPING)
            await asyncio.sleep(4)

    task = asyncio.create_task(keep_typing())
    try:
        yield
    finally:
        task.cancel()


def friendly_error(e: BaseException) -> str:
    """A short explanation of an unexpected error, for the chat."""
    if isinstance(e, gspread.WorksheetNotFound):
        return f"The sheet has no tab named '{e}'. Check the tab name (e.g. Remarks)."
    if isinstance(e, gspread.exceptions.APIError):
        return "Google Sheets refused the request. Try again in a minute; if it keeps happening, check Vercel → Logs."
    return f"{type(e).__name__}: {str(e)[:200]}"


def parse_log_text(text: str) -> dict:
    """'/log date | marking | ...' -> flight dict. Raises ValueError with a readable message."""
    parts = [p.strip() for p in text.partition(" ")[2].split("|")]
    if len(parts) < 8:
        raise ValueError(USAGE)
    f = {
        "date": parse_date(parts[0]),
        "marking": parts[1].upper(),
        "captain": parts[2].upper(),
        "capacity": parse_capacity(parts[3]),
        "from": parse_airport(parts[4]),
        "to": parse_airport(parts[5]),
        "dep": parse_time(parts[6]),
        "arr": parse_time(parts[7]),
        "notes": " | ".join(parts[8:]).strip(),
    }
    f["type"] = lookup_type(f["marking"])
    if not f["type"]:
        raise ValueError(f"Marking {f['marking']} isn't in the {AIRCRAFT_TAB} tab.")
    return f


CONFIRM_BUTTONS = InlineKeyboardMarkup([[InlineKeyboardButton("✅ Log it", callback_data="ok"),
                                         InlineKeyboardButton("❌ Cancel", callback_data="no")]])


async def log_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return await update.message.reply_text("Not authorised.")
    details = update.message.text.partition(" ")[2].strip()
    if not details or details.lower() == "start":
        return await start_form(update, ctx)      # the fill-in card
    # A placeholder reply appears straight away, so it's clear the message arrived. It's a reply
    # *to* the /log message: when ✅ is tapped, the bot reads the flight back from that quoted
    # message, so nothing has to be kept in memory between the two steps (needed on Vercel).
    status = await update.message.reply_text("⏳ Checking…", do_quote=True)
    async with typing(update, ctx):
        try:
            f = await asyncio.to_thread(parse_log_text, update.message.text)
        except ValueError as e:
            return await status.edit_text(str(e))
        except Exception as e:
            logging.exception("/log failed")
            return await status.edit_text(f"⚠️ Couldn't check the flight. {friendly_error(e)}")

    mins = minutes_between(f["dep"], f["arr"])
    summary = (
        f"{f['date']:%d-%b-%y}  {f['type']} {f['marking']}\n"
        f"Captain: {f['captain']}  ({f['capacity']})\n"
        f"{f['from']} → {f['to']}   {f['dep']}–{f['arr']} UTC\n"
        f"Block time: {fmt_minutes(mins)}"
        + (f"\nNote: {f['notes']}" if f["notes"] else "")
    )
    await status.edit_text(summary, reply_markup=CONFIRM_BUTTONS)


async def on_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not allowed(update):
        return
    if q.data == "no":
        return await q.edit_message_text("Cancelled.")

    original = q.message.reply_to_message if q.message else None
    if original is None or not (original.text or "").startswith("/log"):
        return await q.edit_message_text("Couldn't find the original /log message. Please send it again.")

    # Remove the buttons first, so a quick second tap can't log the flight twice.
    await q.edit_message_text(q.message.text + "\n\n⏳ Logging…")
    try:
        async with typing(update, ctx):
            f = await asyncio.to_thread(parse_log_text, original.text)
            _, msg = await asyncio.to_thread(write_flight, f)
    except ValueError as e:
        return await q.edit_message_text(str(e))
    except Exception as e:   # Google unreachable: offer the buttons again
        logging.exception("Write failed")
        return await q.edit_message_text(f"{q.message.text}\n\n⚠️ Couldn't write to the sheet. "
                                         f"{friendly_error(e)}\nTap ✅ to try again.",
                                         reply_markup=CONFIRM_BUTTONS)
    await q.edit_message_text(f"{q.message.text}\n\n{msg}")


# ======================================================================================
# Fill-in card: /log (no details) or the "✈️ Log flight" button opens a card with one
# button per field. Taps pick from choices; a few fields are typed. The half-filled card
# is kept in a hidden "Drafts" tab (one row per pilot), because on Vercel nothing stays
# in memory between taps.
# ======================================================================================
LOG_BUTTON = "✈️ Log flight"
DRAFTS_TAB = "Drafts"
DRAFTS_HEADER = ["Telegram ID", "Draft (used by the bot, don't edit)", "Updated (UTC)"]
FIELDS = ["date", "marking", "captain", "capacity", "from", "to", "dep", "arr"]
RECENT_MAX = 6
PROMPTS = {
    "date": "👉 Type the date (UTC), e.g. 3-Nov-26 or 03/11/26",
    "marking": "👉 Type the tail, e.g. 9V-NCM or just NCM",
    "captain": "👉 Type the captain's name",
    "route": "👉 Type the route, e.g. WSSS VVTS",
    "times": "👉 Type departure and arrival (UTC), e.g. 2303 0106",
    "note": "👉 Type a note (optional, not printed)",
}
MENU_HINT = {"marking": "👉 Pick the tail", "captain": "👉 Pick the captain",
             "capacity": "👉 Pick your capacity", "date": "👉 Pick the date",
             "route": "👉 Pick or type the route"}


def blank_draft(old: dict | None = None) -> dict:
    old = old or {}
    return {"f": {k: "" for k in FIELDS + ["type", "notes"]}, "awaiting": None,
            "card": None, "chat": None, "menu": None,
            "recent_tails": old.get("recent_tails", []), "recent_capts": old.get("recent_capts", []),
            "last": old.get("last")}


# ---------- Drafts tab ----------
def drafts_ws():
    try:
        return book.worksheet(DRAFTS_TAB)
    except gspread.WorksheetNotFound:
        ws = get_or_create(DRAFTS_TAB, DRAFTS_HEADER)
        with contextlib.suppress(Exception):
            ws.hide()               # keep it out of the way; it's never printed
        return ws


def load_draft(uid: int):
    """(row number or None, draft dict)."""
    ws = drafts_ws()
    for n, r in enumerate(ws.get_all_values()[1:], start=2):
        if cell(r, 0) == str(uid):
            try:
                d = json.loads(cell(r, 1))
                base = blank_draft(d)
                base.update(d)
                return n, base
            except ValueError:
                return n, blank_draft()
    return None, blank_draft()


def save_draft(uid: int, row, draft: dict):
    ws = drafts_ws()
    values = [str(uid), json.dumps(draft, ensure_ascii=False),
              datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")]
    if row:
        ws.update(range_name=f"A{row}:C{row}", values=[values], value_input_option="RAW")
    else:
        ws.append_row(values, value_input_option="RAW")


# ---------- Card ----------
def complete(f: dict) -> bool:
    return all(f.get(k) for k in FIELDS) and bool(f.get("type"))


def card_text(d: dict, prompt: str = "") -> str:
    f = d["f"]
    dash = "—"
    date_s = datetime.strptime(f["date"], "%Y-%m-%d").strftime("%d-%b-%y") if f["date"] else dash
    tail = f"{f['marking']} ({f['type']})" if f["marking"] else dash
    route = f"{f['from']} → {f['to']}" if f["from"] else dash
    times = dash
    if f["dep"]:
        times = f"{f['dep']} → {f['arr']}   (block {fmt_minutes(minutes_between(f['dep'], f['arr']))})"
    lines = ["✈️ New flight  ·  all times UTC", "",
             f"📅 Date:  {date_s}", f"🛩 Tail:  {tail}", f"👨‍✈️ Captain:  {f['captain'] or dash}",
             f"🎖 Capacity:  {f['capacity'] or dash}", f"🛫 Route:  {route}", f"🕐 Times:  {times}",
             f"📝 Note:  {f['notes'] or dash}"]
    if prompt:
        lines += ["", prompt]
    elif complete(f):
        lines += ["", "Check everything, then tap ✅ Save."]
    return "\n".join(lines)


def btn(label: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(label, callback_data=data)


def main_keyboard(d: dict) -> InlineKeyboardMarkup:
    f = d["f"]
    tick = lambda ok: " ✓" if ok else ""
    rows = [[btn("📅 Date" + tick(f["date"]), "f:date"), btn("🛩 Tail" + tick(f["marking"]), "f:tail")],
            [btn("👨‍✈️ Captain" + tick(f["captain"]), "f:capt"), btn("🎖 Capacity" + tick(f["capacity"]), "f:cap")],
            [btn("🛫 Route" + tick(f["from"]), "f:route"), btn("🕐 Times" + tick(f["dep"]), "f:times")],
            [btn("📝 Note" + tick(f["notes"]), "f:note")]]
    last = [btn("✅ Save", "form:save")] if complete(f) else []
    rows.append(last + [btn("❌ Cancel", "form:cancel")])
    return InlineKeyboardMarkup(rows)


def menu_keyboard(d: dict, menu: str) -> InlineKeyboardMarkup:
    back = [btn("⬅ Back", "form:back")]
    if menu == "date":
        today = datetime.now(timezone.utc).date()
        return InlineKeyboardMarkup([[btn(f"Today · {today:%d-%b-%y}", "v:date:today")],
                                     [btn("⌨️ Type a date", "v:date:type")], back])
    if menu == "tail":
        tails = d["recent_tails"]
        rows = [[btn(t, f"v:tail:{t}") for t in tails[i:i + 3]] for i in range(0, len(tails), 3)]
        rows += [[btn("📋 All tails", "v:tail:*all"), btn("⌨️ Type", "v:tail:*type")], back]
        return InlineKeyboardMarkup(rows)
    if menu == "alltails":
        tails = sorted(aircraft_map())
        rows = [[btn(t, f"v:tail:{t}") for t in tails[i:i + 3]] for i in range(0, len(tails), 3)]
        back_to = "f:tail" if d["recent_tails"] else "form:back"
        return InlineKeyboardMarkup(rows + [[btn("⌨️ Type", "v:tail:*type"), btn("⬅ Back", back_to)]])
    if menu == "capt":
        capts = d["recent_capts"]
        rows = [[btn(c.title(), f"v:capt:{i}")] for i, c in enumerate(capts)]
        return InlineKeyboardMarkup(rows + [[btn("⌨️ Type a name", "v:capt:*type")], back])
    if menu == "cap":
        return InlineKeyboardMarkup([[btn("P1 U/S", "v:cap:P1 U/S"), btn("P2", "v:cap:P2")], back])
    if menu == "route":
        rows = []
        last = d.get("last")
        if last:
            rows.append([btn(f"↩ {last['to']} → {last['from']}", "v:route:ret")])
        return InlineKeyboardMarkup(rows + [[btn("⌨️ Type route", "v:route:*type")], back])
    return InlineKeyboardMarkup([back])


async def safe_edit(q, text: str, markup=None):
    """Edit the card, ignoring Telegram's 'message is not modified' error."""
    try:
        await q.edit_message_text(text, reply_markup=markup)
    except Exception as e:
        if "not modified" not in str(e).lower():
            raise


async def send_card(update: Update, ctx, uid: int, row, d: dict, prompt: str = "", markup=None):
    """Post the card as a new message at the bottom of the chat and remove the previous card."""
    old = d.get("card")
    msg = await update.effective_message.reply_text(card_text(d, prompt), reply_markup=markup or main_keyboard(d))
    if old and getattr(ctx, "bot", None) and d.get("chat"):
        with contextlib.suppress(Exception):
            await ctx.bot.delete_message(d["chat"], old)
    d["card"], d["chat"] = msg.message_id, update.effective_chat.id if update.effective_chat else None
    await asyncio.to_thread(save_draft, uid, row, d)


async def start_form(update: Update, ctx, prefill_from_last: bool = False):
    uid = update.effective_user.id
    async with typing(update, ctx):
        row, old = await asyncio.to_thread(load_draft, uid)
    d = blank_draft(old)
    last = d.get("last")
    if prefill_from_last and last:
        d["f"].update(date=last["arr_date"], marking=last["marking"], type=last["type"],
                      captain=last["captain"], **{"from": last["to"]}, to=last["from"])
    d["card"], d["chat"] = old.get("card"), old.get("chat")   # so the old card gets removed
    await send_card(update, ctx, uid, row, d)


# ---------- Typed values ----------
def apply_text(d: dict, field: str, text: str):
    """Put a typed value into the draft. Raises ValueError with a readable message."""
    f, text = d["f"], text.strip()
    if field == "date":
        f["date"] = parse_date(text).isoformat()
    elif field == "marking":
        m = text.upper().replace(" ", "")
        if "-" not in m and len(m) == 3:
            m = "9V-" + m
        t = aircraft_map().get(m)
        if not t:
            raise ValueError(f"{m} isn't in the {AIRCRAFT_TAB} tab. Check the tail, or add it there first.")
        f["marking"], f["type"] = m, t
    elif field == "captain":
        if not text or len(text) > 40:
            raise ValueError("Type the captain's name (up to 40 characters).")
        f["captain"] = re.sub(r"\s+", " ", text).upper()
    elif field == "route":
        codes = re.findall(r"[A-Za-z]{4}", text)
        if len(codes) != 2:
            raise ValueError("Type two 4-letter ICAO codes, e.g. WSSS VVTS")
        f["from"], f["to"] = parse_airport(codes[0]), parse_airport(codes[1])
    elif field == "times":
        tokens = re.findall(r"\d{1,2}:\d{2}|\d{3,4}", text)
        if len(tokens) != 2:
            raise ValueError("Type departure and arrival, e.g. 2303 0106")
        f["dep"], f["arr"] = (parse_time(t if ":" in t else t.zfill(4)) for t in tokens)
    elif field == "note":
        f["notes"] = text[:200]


def remember(lst: list, value: str) -> list:
    return ([value] + [x for x in lst if x != value])[:RECENT_MAX]


def draft_to_flight(f: dict) -> dict:
    out = dict(f)
    out["date"] = datetime.strptime(f["date"], "%Y-%m-%d").date()
    return out


# ---------- Handlers ----------
async def form_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Plain text: either the Log flight button, or a value the card asked for."""
    if not allowed(update):
        return await update.message.reply_text("Not authorised.")
    text = update.message.text or ""
    if text.strip() == LOG_BUTTON:
        return await start_form(update, ctx)
    uid = update.effective_user.id
    async with typing(update, ctx):
        row, d = await asyncio.to_thread(load_draft, uid)
        field = d.get("awaiting")
        if not field:
            return await update.message.reply_text(f"Tap {LOG_BUTTON} or send /log to log a flight.")
        try:
            await asyncio.to_thread(apply_text, d, field, text)
        except ValueError as e:
            return await update.message.reply_text(f"⚠️ {e}")
    d["awaiting"] = None
    await send_card(update, ctx, uid, row, d)


async def form_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not allowed(update):
        return await q.answer()
    uid = update.effective_user.id
    row, d = await asyncio.to_thread(load_draft, uid)
    data = q.data

    if data in ("form:next", "form:new"):
        await q.answer()
        await q.edit_message_reply_markup(reply_markup=None)
        d["card"] = None                     # keep the saved card in the chat
        await asyncio.to_thread(save_draft, uid, row, d)
        return await start_form(update, ctx, prefill_from_last=(data == "form:next"))

    if d.get("card") != q.message.message_id:
        return await q.answer("This card is out of date. Use the latest one, or tap ✈️ Log flight.",
                              show_alert=True)
    await q.answer()
    f = d["f"]

    async def show_main(prompt=""):
        d["awaiting"], d["menu"] = None, None
        await asyncio.to_thread(save_draft, uid, row, d)
        await safe_edit(q, card_text(d, prompt), main_keyboard(d))

    async def show_menu(menu, hint):
        d["awaiting"], d["menu"] = None, menu
        await asyncio.to_thread(save_draft, uid, row, d)
        await safe_edit(q, card_text(d, hint), menu_keyboard(d, menu))

    async def ask(field):
        d["awaiting"] = field
        await asyncio.to_thread(save_draft, uid, row, d)
        await safe_edit(q, card_text(d, PROMPTS[field]), menu_keyboard(d, "back"))

    # Field buttons
    if data == "f:date":
        return await show_menu("date", MENU_HINT["date"])
    if data == "f:tail":
        if not d["recent_tails"]:
            return await show_menu("alltails", MENU_HINT["marking"])
        return await show_menu("tail", MENU_HINT["marking"])
    if data == "f:capt":
        if not d["recent_capts"]:
            return await ask("captain")
        return await show_menu("capt", MENU_HINT["captain"])
    if data == "f:cap":
        return await show_menu("cap", MENU_HINT["capacity"])
    if data == "f:route":
        if not d.get("last"):
            return await ask("route")
        return await show_menu("route", MENU_HINT["route"])
    if data == "f:times":
        return await ask("times")
    if data == "f:note":
        return await ask("note")
    if data == "form:back":
        return await show_main()

    # Choices
    if data == "v:date:today":
        f["date"] = datetime.now(timezone.utc).date().isoformat()
        return await show_main()
    if data == "v:date:type":
        return await ask("date")
    if data == "v:tail:*all":
        return await show_menu("alltails", MENU_HINT["marking"])
    if data == "v:tail:*type":
        return await ask("marking")
    if data.startswith("v:tail:"):
        try:
            await asyncio.to_thread(apply_text, d, "marking", data[7:])
        except ValueError as e:
            return await show_main(f"⚠️ {e}")
        return await show_main()
    if data == "v:capt:*type":
        return await ask("captain")
    if data.startswith("v:capt:"):
        i = int(data[7:])
        if i < len(d["recent_capts"]):
            f["captain"] = d["recent_capts"][i]
        return await show_main()
    if data.startswith("v:cap:"):
        f["capacity"] = data[6:]
        return await show_main()
    if data == "v:route:ret" and d.get("last"):
        f["from"], f["to"] = d["last"]["to"], d["last"]["from"]
        return await show_main()
    if data == "v:route:*type":
        return await ask("route")

    if data == "form:cancel":
        nd = blank_draft(d)
        await asyncio.to_thread(save_draft, uid, row, nd)
        return await safe_edit(q, "❌ Cancelled. Nothing was saved.")

    if data == "form:save":
        if not complete(f):
            return await show_main("⚠️ Some fields are still empty.")
        await safe_edit(q, card_text(d, "⏳ Saving…"))
        try:
            async with typing(update, ctx):
                ok, msg = await asyncio.to_thread(write_flight, draft_to_flight(f))
        except Exception as e:
            logging.exception("Save failed")
            return await safe_edit(q, card_text(d, f"⚠️ Couldn't save. {friendly_error(e)}"),
                                   main_keyboard(d))
        if not ok and msg.startswith("Already logged"):
            return await safe_edit(q, card_text(d, f"⚠️ {msg}"), main_keyboard(d))
        # Remember this flight for next time, then start a clean draft.
        arr_date = draft_to_flight(f)["date"]
        if f["arr"] < f["dep"]:
            arr_date += timedelta(days=1)
        nd = blank_draft(d)
        nd["recent_tails"] = remember(d["recent_tails"], f["marking"])
        nd["recent_capts"] = remember(d["recent_capts"], f["captain"])
        nd["last"] = {"marking": f["marking"], "type": f["type"], "captain": f["captain"],
                      "from": f["from"], "to": f["to"], "arr_date": arr_date.isoformat()}
        nd["card"], nd["chat"] = None, d["chat"]   # the saved card stays in the chat as a record
        await asyncio.to_thread(save_draft, uid, row, nd)
        done = card_text(d).replace("✈️ New flight", "✅ Saved" if ok else "🕓 Waiting")
        done = done.replace("\n\nCheck everything, then tap ✅ Save.", "")
        return await safe_edit(q, f"{done}\n\n{msg}", InlineKeyboardMarkup(
            [[btn("➕ Next sector", "form:next"), btn("✈️ New flight", "form:new")]]))


async def retry_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return await update.message.reply_text("Not authorised.")
    async with typing(update, ctx):
        msg = await asyncio.to_thread(retry_pending)
    await update.message.reply_text(msg)


async def page_photo(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """A photo of a paper logbook page: transcribe, check, and stage it for review."""
    if not allowed(update):
        return await update.message.reply_text("Not authorised.")
    m = update.message
    if m.document:
        tg_file, mime, compressed = await m.document.get_file(), m.document.mime_type, False
    else:
        tg_file, mime, compressed = await m.photo[-1].get_file(), "image/jpeg", True

    status = await m.reply_text("⏳ Reading the page… this can take up to a minute.")
    batch = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    try:
        async with typing(update, ctx):
            image = bytes(await tg_file.download_as_bytearray())
            page = await asyncio.to_thread(extract.read_page, image, mime, m.caption or "")
            summary = await asyncio.to_thread(stage_page, page, m.caption or "", batch)
    except Exception as e:
        logging.exception("Backfill failed")
        return await status.edit_text(f"⚠️ Couldn't process the page. {friendly_error(e)}")
    if compressed:
        summary += "\n\nTip: send pages as a File, not a Photo. Telegram compresses photos, which hurts accuracy."
    await status.edit_text(summary)


async def commit_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return await update.message.reply_text("Not authorised.")
    await update.message.reply_text("⏳ Writing approved rows…")
    async with typing(update, ctx):
        msg = await asyncio.to_thread(commit_backfill)
    await update.message.reply_text(msg)


async def on_error(update, ctx: ContextTypes.DEFAULT_TYPE):
    """Any error not handled above: log it and tell the user, instead of staying silent."""
    logging.error("Error while handling an update", exc_info=ctx.error)
    msg = update.effective_message if isinstance(update, Update) else None
    if msg:
        with contextlib.suppress(Exception):
            await msg.reply_text(f"⚠️ Something went wrong. {friendly_error(ctx.error)}\n"
                                 f"Check the sheet before trying again.")


def build_application() -> Application:
    """The bot with all its handlers. Used by both polling (bot.py) and the webhook (app.py)."""
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler(["start", "help"], start))
    app.add_handler(CommandHandler("log", log_cmd))
    app.add_handler(CommandHandler("retry", retry_cmd))
    app.add_handler(CommandHandler("commit", commit_cmd))
    app.add_handler(MessageHandler(filters.PHOTO | filters.Document.IMAGE, page_photo))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, form_text))
    app.add_handler(CallbackQueryHandler(form_button, pattern=r"^(f|v|form):"))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_error_handler(on_error)
    return app


def main():
    """Local mode: poll Telegram for messages. For Vercel, see app.py."""
    if not ALLOWED_USERS:
        logging.warning("ALLOWED_USERS is empty: nobody can use the bot. Send /start to get "
                        "your ID, add it to .env, then restart.")
    # Polling removes any webhook, which would silently take the Vercel bot offline.
    async def webhook_info():
        async with Bot(BOT_TOKEN) as b:
            return await b.get_webhook_info()
    hook = asyncio.run(webhook_info())
    if hook.url:
        raise SystemExit(f"This bot is live on a webhook ({hook.url}).\n"
                         f"Running it here would switch the live bot off. To test locally anyway, "
                         f"run:  py set_webhook.py --delete   (and set it again afterwards).")
    build_application().run_polling()


if __name__ == "__main__":
    main()