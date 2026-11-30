"""
Read-only setup check. Run before starting the bot:  py check_setup.py
Confirms the keys work and the sheet is laid out the way bot.py expects. Writes nothing.
"""

import asyncio
import os
import re

from dotenv import load_dotenv

load_dotenv()
problems = 0


def ok(msg):
    print(f"  OK   {msg}")


def fail(msg):
    global problems
    problems += 1
    print(f"  FAIL {msg}")


print("1. Settings (.env)")
for key in ("BOT_TOKEN", "SHEET_ID"):
    (ok if os.environ.get(key) else fail)(key + (" set" if os.environ.get(key) else " is empty"))
ids = [x for x in os.environ.get("ALLOWED_USERS", "").replace(" ", "").split(",") if x]
bad = [x for x in ids if not x.lstrip("-").isdigit()]
if bad:
    fail(f"ALLOWED_USERS has non-numbers: {bad} (use number IDs, not @usernames)")
elif ids:
    ok(f"ALLOWED_USERS has {len(ids)} ID(s)")
else:
    fail("ALLOWED_USERS is empty: nobody can use the bot. Send /start to get your ID")
creds = os.environ.get("GOOGLE_CREDS", "service_account.json").strip()
creds_is_json = creds.startswith("{")
if creds_is_json:
    ok("GOOGLE_CREDS holds the key JSON directly")
else:
    if not os.path.isabs(creds):
        creds = os.path.join(os.path.dirname(os.path.abspath(__file__)), creds)
    (ok if os.path.exists(creds) else fail)(f"key file {'found' if os.path.exists(creds) else 'NOT found'}: {creds}")

print("2. Telegram")
try:
    from telegram import Bot
    async def tg():
        async with Bot(os.environ["BOT_TOKEN"]) as b:
            return await b.get_me(), await b.get_webhook_info()
    me, hook = asyncio.run(tg())
    ok(f"token works, bot is @{me.username}")
    if hook.url:
        ok(f"webhook mode: messages go to {hook.url}")
        if hook.last_error_message:
            fail(f"Telegram's last delivery error: {hook.last_error_message}")
    else:
        ok("polling mode (no webhook): run `py bot.py` to start the bot")
    secret = os.environ.get("WEBHOOK_SECRET", "")
    if secret and not re.fullmatch(r"[A-Za-z0-9_-]{16,256}", secret):
        fail("WEBHOOK_SECRET must be 16-256 characters of A-Z, a-z, 0-9, _ or -")
except Exception as e:
    fail(f"Telegram: {e}")

print("3. Google Sheet")
try:
    import gspread
    import json
    gc = (gspread.service_account_from_dict(json.loads(creds)) if creds_is_json
          else gspread.service_account(filename=creds))
    book = gc.open_by_key(os.environ["SHEET_ID"])
    tabs = [ws.title for ws in book.worksheets()]
    ok(f"opened '{book.title}' (tabs: {', '.join(tabs)})")

    (ok if "Remarks" in tabs else fail)(f"tab 'Remarks' {'exists' if 'Remarks' in tabs else 'missing'}")

    # ---- Month tabs ("APR 26") ----
    from datetime import datetime
    from gspread.utils import ValueRenderOption

    def norm(t):
        return re.sub(r"[\s\-_]+", " ", t.strip()).upper()

    def c(r, i):
        return str(r[i]).strip() if i < len(r) else ""

    months = []
    for ws in book.worksheets():
        try:
            months.append((datetime.strptime(norm(ws.title).title(), "%b %y"), ws))
        except ValueError:
            pass
        else:
            if ws.title != norm(ws.title):
                print(f"  WARN tab '{ws.title}' works, but rename it to '{norm(ws.title)}' to keep things tidy")
    months.sort(key=lambda m: m[0])
    if not months:
        fail("no month tabs found (name them like APR 26)")

    prev = None   # (title, last carried-forward row number)
    for d, ws in months:
        data = ws.get_values(value_render_option=ValueRenderOption.formula)
        flight, inside, carried, brought = [], False, [], []
        for i, r in enumerate(data):
            if any(str(x).strip().upper() == "IN CHARGE" for x in r):
                inside = True
            elif c(r, 8).upper().startswith("TOTAL CARRIED"):
                inside = False
                carried.append(i + 1)
            elif "BROUGHT" in c(r, 8).upper():
                brought.append(i)
            elif inside:
                flight.append(i)
        if not flight or not carried:
            fail(f"{ws.title}: layout not recognised (needs an 'IN CHARGE' header row and "
                 f"'TOTAL CARRIED FORWARD' in column I)")
            prev = None
            continue
        free = sum(1 for i in flight if not c(data[i], 1))
        ok(f"{ws.title}: {len(flight)} flight rows, {free} empty")

        # Brought-forward totals (K-N) should point at the previous month's last carried-forward row
        if prev and brought:
            row = data[brought[0]]
            for col, letter in zip(range(10, 14), "KLMN"):
                f = c(row, col)
                m = re.search(r"'?([^'!]+)'?!\$?([A-Z]+)\$?(\d+)", f)
                if not m or norm(m.group(1)) != norm(prev[0]) or int(m.group(3)) != prev[1]:
                    fail(f"{ws.title}!{letter}{brought[0] + 1} brought forward is '{f or 'blank'}', "
                         f"expected ='{prev[0]}'!{letter}{prev[1]}")
        if prev and (d.year, d.month) != ((prev[2].year + prev[2].month // 12), prev[2].month % 12 + 1):
            print(f"  WARN month gap between {prev[0]} and {ws.title}")
        prev = (ws.title, carried[-1], d)

    if "Remarks" in tabs:
        marks = [r[1] for r in book.worksheet("Remarks").get_all_values()[1:] if len(r) > 1 and r[1]]
        messy = [m for m in marks if m != m.strip()]
        ok(f"{len(marks)} aircraft markings")
        if messy:
            fail(f"markings with extra spaces: {messy}")
except Exception as e:
    fail(f"Google: {e}  (is the sheet shared with the service account email?)")

print("4. OpenAI (backfill only)")
if not os.environ.get("OPENAI_API_KEY"):
    print("  SKIP no OPENAI_API_KEY")
else:
    try:
        from openai import OpenAI
        model = os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
        OpenAI().models.retrieve(model)
        ok(f"key works, model {model} available")
    except Exception as e:
        fail(f"OpenAI: {e}")

print("\nAll good." if not problems else f"\n{problems} problem(s) to fix.")
