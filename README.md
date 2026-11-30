# Pilot Logbook Bot

A Telegram bot that lets an airline pilot log a flight from his phone in one message, and digitise old handwritten logbook pages from a photo. Every entry lands in his existing spreadsheet logbook, which keeps its printed, audit-ready layout unchanged.

## The problem

In Singapore, every flight crew member must keep a personal flying log book. Each entry has to be made at the end of the flight, or as soon as reasonably practicable afterwards. It records the date, departure and arrival points, time flown, aircraft type and registration, the capacity the pilot flew in, and special conditions such as night flying ([Air Navigation Order, para. 22](https://www.caas.gov.sg/docs/default-source/docs---legal/air-navigation-order_mar2026.pdf)).

For a short-haul airline first officer, that means three or four entries on a typical duty day, often finished after midnight. The pilot I built this for keeps his logbook in Excel, formatted to match the paper logbook so he can print it for licence checks. In practice:

- **Entries pile up.** Typing a row into a dense spreadsheet on a phone after a duty is slow, so flights get logged days later from memory or the roster.
- **The arithmetic is error-prone.** Flights crossing midnight UTC produced negative durations, and day/night time was split by hand. One sector in the March sheet was split 0:10 day / 2:43 night when it fell entirely in the night window.
- **The format can't change.** Commercial logbook apps solve entry and calculation, but replace the layout. He wanted his own printout, unchanged.
- **Years of history are still on paper.** Earlier flights exist only in handwritten logbooks. Retyping them by hand is slow, and every retyped digit is a new chance for error.

**Problem statement:** *How might a pilot log each flight within minutes of landing, from his phone, without retyping, without calculation errors, and without changing the logbook format he prints for the authority? And how might he bring his paper history into the same record without retyping it?*

## The approach

| Constraint | Design decision |
|---|---|
| Printed layout must not change | The bot writes only the raw fields (B–J) into the existing month tab. The sheet's own formulas still calculate day/night time. |
| Logging must be fast on a phone | One Telegram message per flight. The aircraft type is looked up from the tail number. No app to install. |
| Wrong entries are costly | Every entry is parsed, validated (ICAO codes, UTC times, capacity), and shown back for ✅/❌ confirmation before anything is written. Duplicates are blocked. |
| The bot must never damage the sheet | If the month tab is missing or full, the flight is held in a `Pending` tab instead of being written somewhere wrong. New month tabs are added by hand. |
| Personal debriefs are private | Notes go to a separate `Notes` tab that is never part of the printout. |
| Paper pages must be digitised without retyping | A vision model transcribes a page photo into structured rows (strict JSON schema). It only reads; it doesn't calculate or correct. |
| AI misreads must not reach the record | Each row is cross-checked: the hours written in the time columns must equal arrival minus departure, and each column must add up to the page's handwritten total. A misread digit breaks one of these sums. Rows land in a review tab first and are only written after a person marks them OK. |

**Out of scope (for now):** instrument time, simulator sessions and in-flight tests, which the regulation also lists; local-time conversion; calculating day/night in the bot itself; multiple pilots.

**What success looks like:** every flight logged within 24 hours of landing, with no manual time corrections, over one month of real use. *(Not yet measured. This is the target for the pilot test.)*

## What it does

- Logs a flight from **one message** in any order, asks only for what's missing, and shows flight time and the day/night split before Save
- Pre-fills the return leg with **➕ Next sector**
- Looks up the aircraft type from the tail number
- Shows a summary with block time and asks you to confirm before writing
- Writes into the correct month tab (columns B–J only)
- Blocks duplicates (same date, route and departure time)
- Holds flights in a `Pending` tab if the month tab is missing or full
- Saves personal notes to a separate `Notes` tab, so they never appear on the printout
- Reads photos of old paper logbook pages into a `Backfill` review tab, then writes approved rows with `/commit`

## Logging a flight

Send the whole flight in **one message**, in any order (times UTC):
```
3/11 NCM P1 WSSS-VVTS 2303-0106 Khor Yong Kok
```
| Part | Written as | Notes |
|---|---|---|
| Date | `3/11`, `3-Nov`, `3/11/26` | Leave it out for the latest departure. No year = this year, or last year if that would be in the future |
| Tail | `NCM` or `9V-NCM` | Must be in `Remarks`; the type is looked up |
| Capacity | `P1` or `P2` | `P1` is saved as `P1 U/S` |
| Route | `WSSS-VVTS` | **Joined with `-`**, so names like KHOR or LIAN aren't mistaken for airports |
| Times | `2303-0106` | Joined with `-`. `2303 0106` also works |
| Captain | `Khor Yong Kok` | Whatever is left over. `Capt` is ignored |
| Note | `note: gusty landing` | Optional, at the end. Goes to the `Notes` tab, never printed |

If something is missing, the bot lists what it understood and asks for **just the missing parts**. When everything is there, it shows:
```
✈️ WSSS → VVTS
🛩 A321 NEO 9V-NCM · P1 U/S · Capt KHOR YONG KOK
🕐 3-Nov 23:03 → 4-Nov 01:06 UTC

⏱ Flight time: 2 h 03 min
   Day 2:03 · Night 0:00
[✅ Save] [✏️ Edit] [❌ Cancel]
```
Nothing is written until **Save**. **Edit** takes just the part to change (e.g. `P2` or `0208-0406`). After saving, **➕ Next sector** starts the return leg with the tail, captain and reversed route filled in, so only capacity and times are left.

**Checks:** same From/To blocks saving. A flight over 16 hours (usually swapped times), a future date, or a leg that doesn't start where the last one ended shows a ⚠️ warning but can still be saved.

**Day/night in the summary** uses the same rule as the sheet (night = 11:00–23:00 UTC, `NIGHT_START`/`NIGHT_END` in `bot.py`). If you change one, change the other; `tests/test_form.py` checks them against known flights.

The pending flight is kept in a hidden `Drafts` tab (one row per pilot), so it survives between messages on Vercel.

## Commands

| Command | What it does |
|---|---|
| `/start` or `/help` | Shows your Telegram ID, the help text and the ✈️ Log flight button |
| `/log` | Shows the one-message format (or send the flight straight away) |
| `/log date \| … ` | The older pipe-separated format, still accepted (below) |
| `/retry` | Writes flights waiting in `Pending` after a new month tab is added |
| *(send a page image)* | Transcribes a paper logbook page into the `Backfill` tab |
| `/commit` | Writes every `Backfill` row with Status `OK` into its month tab |

To show these in Telegram's menu, in **@BotFather → /mybots → your bot → Edit Bot → Edit Commands**, send:
```
log - Log a flight
retry - Retry pending flights
commit - Write approved backfill rows
help - How to use the bot
```

### Older pipe format (still accepted)

**Format (all times UTC, fields separated by `|`):**
```
/log date | marking | captain | capacity | from | to | dep | arr | notes (optional)
```
**Example:**
```
/log 3-Apr-26 | 9V-NCM | KHOR YONG KOK | P1 U/S | WSSS | VVTS | 2303 | 0106 | Gusty on landing
```
- Date: `3-Apr-26`, `03/04/26` or `2026-04-03`
- Capacity: `P1`, `P1 U/S` or `P2`
- Airports: 4-letter ICAO codes
- Times: `HHMM` or `HH:MM`, in UTC

## Backfilling paper pages

1. Photograph one page, flat and well lit, with the whole page in frame.
2. In Telegram, send it to the bot **as a File** (📎 → File), not as a Photo. Telegram compresses photos, and small digits get lost.
3. Add the **year as the caption**, e.g. `2019`. Paper pages usually write dates as `3/4`, without the year.
4. The bot replies with a summary. Rows go to the `Backfill` tab:

| Column | Meaning |
|---|---|
| `Check` | Why a row needs attention: unreadable field, unknown tail, written hours ≠ arrival − departure, model unsure |
| `Status` | `OK` (passed every check, and the page total matched) or `REVIEW` |

5. Open the `Backfill` tab next to the paper page. Fix any flagged values and change `Status` to `OK`.
6. Send `/commit`. Each `OK` row is re-checked and written to its month tab, and its Status becomes `WRITTEN`, `DUPLICATE` or `PENDING` (no month tab yet; add it, then `/retry`).

**Why a row can be flagged even when it looks right:** if the page's column totals don't match the rows, the bot can't tell which row is wrong, so every row on that page is set to `REVIEW`. Pages with no handwritten total are always set to `REVIEW`, because there's nothing to check them against.

Process pages in date order. Rows are written in the order they're committed.

## Sheet requirements

The Google Sheet has **one tab per month**, plus a few helper tabs:

| Tab | Contents |
|---|---|
| `MAR 26`, `APR 26`, `MAY 26`… | One month of the printed logbook each |
| `Remarks` | Column A = aircraft type, column B = marking (row 1 = headers) |
| `Pending`, `Notes`, `Backfill`, `Drafts` | Created automatically by the bot; not printed (`Drafts` is hidden) |

Each month tab needs:
1. **The name `MMM YY`** in capitals, e.g. `APR 26`. The bot also accepts `Apr 26` or `APR-26`, but keep them consistent.
2. **A header row containing `IN CHARGE`** (the Day/Night "In charge" sub-header). Flight rows start on the next row.
3. **`TOTAL CARRIED FORWARD` in column I** below the flight rows.
4. **Day/night formulas already in K–N** on every flight row, and SUM formulas in the totals rows.

A tab may hold several printed pages (header → flight rows → carried forward, repeated). The bot fills them in order.

### Adding a new month
1. Right-click the last month tab → **Duplicate**, and rename it, e.g. `MAY 26`.
2. Clear the flight rows (B–J only; leave the K–N formulas).
3. **Re-point "Totals brought forward"** in K–N to the previous month's last "Total carried forward" row, e.g. `='APR 26'!K160`. Duplicating copies the *old* link, so this step is easy to miss, and every total after it would be wrong.
4. Run `py check_setup.py`. It flags any brought-forward cell that doesn't point to the previous month.
5. If flights were waiting in `Pending`, send `/retry`.

## Who can use the bot

Only Telegram IDs listed in `ALLOWED_USERS` in `.env` can log flights or send pages. Anyone else gets "Not authorised", except `/start`, which shows them their ID so they can send it to you.

```
ALLOWED_USERS=123456789,987654321
```

Use the **number** ID, not the @username. To add or remove someone, edit `.env` and restart the bot.

## Setup

### 1. Create the Telegram bot
1. In Telegram, message **@BotFather** and send `/newbot`.
2. Copy the bot token.

### 2. Set up Google access
1. In [Google Cloud Console](https://console.cloud.google.com/), create a project.
2. Enable the **Google Sheets API** and **Google Drive API**.
3. Create a **service account**, add a JSON key, and download it.
4. Rename the downloaded key to `service_account.json` and put it in this folder, next to `bot.py`. (On Windows, turn on File name extensions in File Explorer so it doesn't end up as `service_account.json.json`.)
5. Open the Google Sheet and **share it with the service account's email** (`client_email` in the JSON file) as **Editor**.

> If the logbook is currently an Excel file, convert it first: open it in Google Drive → File → Save as Google Sheets. Check the print preview afterwards. Excel macros (e.g. a pop-up calendar) and formula-based dropdowns won't carry over.

### 3. Configure
Copy `.env.example` to `.env` (Windows: `copy .env.example .env`) and fill in:
```
BOT_TOKEN=123456:ABC...          # from BotFather
SHEET_ID=1AbC...xyz              # from the sheet URL: /spreadsheets/d/<SHEET_ID>/edit
ALLOWED_USERS=123456789,987654321  # Telegram number IDs, comma-separated
GOOGLE_CREDS=service_account.json
OPENAI_API_KEY=sk-...            # only needed for backfilling paper pages
OPENAI_MODEL=gpt-4o-mini         # any OpenAI model that accepts images and structured outputs
```

**`GOOGLE_CREDS`** accepts any of these:

| You have | Put in `.env` |
|---|---|
| The key named `service_account.json` next to `bot.py` | `GOOGLE_CREDS=service_account.json` (the default; you can leave it) |
| The key with another name next to `bot.py` | `GOOGLE_CREDS=logbook-key.json` |
| The key in another folder | `GOOGLE_CREDS=C:/Users/you/keys/logbook-key.json` (use forward slashes) |
| A cloud host where you can't upload files | The whole JSON on one line: `GOOGLE_CREDS={"type":"service_account",...}` |

Relative names are looked up next to `bot.py`, so the bot works no matter which folder you start it from.

### 4. Install and run
The bot reads `.env` automatically, so there's no need to set environment variables by hand.

**Windows (PowerShell):**
```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
py bot.py
```
If PowerShell blocks `Activate.ps1`, run this once, then try again:
```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

**Mac / Linux:**
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python3 bot.py
```

Stop the bot with **Ctrl + C**.

**Give yourself access:** start the bot with `ALLOWED_USERS` empty and send it `/start`. It replies with your ID. Have your friend do the same. Put both IDs in `.env` (`ALLOWED_USERS=111,222`), then stop the bot with Ctrl + C and start it again.

## Testing

**1. Logic tests (no internet, no keys needed):**
```powershell
pip install -r requirements-dev.txt
py -m pytest tests -v
```
These use a fake in-memory spreadsheet and a fake Telegram. They cover the webhook's secret check, the ✅/❌ step, parsing, writing into the right month tab (including tabs with several printed pages), never touching the formula columns K–N, duplicates, full or missing tabs, and the backfill checks.

**2. Setup check (read-only, uses your real keys and sheet):**
```powershell
py check_setup.py
```
It confirms the Telegram token, Google access, each month tab's layout, that every month's brought-forward totals point to the previous month's carried-forward row, the aircraft list, and the OpenAI model. It writes nothing.

**3. End-to-end in Telegram:** point `SHEET_ID` at a **copy** of the logbook, run the bot, and work through the test cases in `TESTING.md`.

## Hosting

The bot runs in one of two modes. Requires Python 3.10 or newer (Vercel uses 3.12).

| Mode | How messages arrive | Use it for |
|---|---|---|
| **Polling** (`py bot.py`) | The bot keeps asking Telegram for new messages | Testing on your own computer |
| **Webhook** (`app.py`) | Telegram sends each message to your URL; code runs only then | Vercel, free and always on |

Telegram allows only one mode at a time. `py set_webhook.py --info` shows which one is active.

### Vercel (recommended)

No database is needed: the ✅/❌ step reads the flight back from the `/log` message it replied to, so nothing is kept in memory between messages.

1. **Make a webhook secret** (any long random string) and add it to your local `.env` as `WEBHOOK_SECRET=`:
   ```powershell
   py -c "import secrets; print(secrets.token_urlsafe(32))"
   ```
2. **Push the project to a private GitHub repo.** Check that `.env` and `service_account.json` are *not* in it (`git status`).
3. In Vercel: **Add New → Project → import the repo.** Leave the framework as "Other".
4. **Environment Variables:** add `BOT_TOKEN`, `SHEET_ID`, `ALLOWED_USERS`, `WEBHOOK_SECRET` (same value as step 1), `OPENAI_API_KEY`, `OPENAI_MODEL`. For `GOOGLE_CREDS`, paste the **whole content** of `service_account.json`, because you can't upload the file.
5. **Deploy.** Open the project URL in a browser: it should say "Logbook bot is running."
6. **Connect Telegram to it** from your computer:
   ```powershell
   py set_webhook.py https://your-project.vercel.app
   ```
7. Send `/start` to the bot. If nothing happens, run `py set_webhook.py --info` to see Telegram's last error, and check **Vercel → Logs**.

**If you see `500 FUNCTION_INVOCATION_FAILED` or "Logbook bot can't start":** open the project URL in a browser. It lists what's wrong (missing variable, `GOOGLE_CREDS` set to a file name instead of the JSON content, sheet not shared, etc.) without showing any secret values. For anything else, check **Vercel → your project → Logs**, and look for the last line of the red error.

**Changing environment variables** (e.g. adding someone to `ALLOWED_USERS`) needs a **Redeploy** in Vercel to take effect.

**Testing locally after going live:** `py bot.py` refuses to start while the webhook is set, because polling would switch the live bot off. Run `py set_webhook.py --delete`, test, then run `py set_webhook.py https://...` again.

**Limits on Vercel Hobby:** each message must finish within 5 minutes. A `/log` takes a couple of seconds; a backfill page photo usually takes well under a minute.

### Railway (alternative, always-on)
Runs `bot.py` in polling mode with no code changes, for about $5/month. Push to GitHub, create a project from the repo, add the same variables (no `WEBHOOK_SECRET` needed), set the start command to `python bot.py`, and run `py set_webhook.py --delete` first if a webhook was set.

## Security

- **Never commit** `service_account.json` or `.env`. They're in `.gitignore`.
- If a key or token leaks: revoke the token in BotFather (`/revoke`) and delete the key in Google Cloud Console, then create new ones.
- Only IDs in `ALLOWED_USERS` can log flights or use your OpenAI credit. Strangers who find the bot get "Not authorised". An empty list means nobody can use it.
- Telegram bot chats aren't end-to-end encrypted. Keep sensitive notes minimal.
- **Webhook secret:** Vercel rejects any request without the right `WEBHOOK_SECRET` header. Without it, anyone who found the URL could send a fake message "from" your Telegram ID and write into the logbook. If it leaks, make a new one, update Vercel, redeploy, and run `set_webhook.py` again.
- **Backfill sends page photos to OpenAI.** The photos include captains' names, routes and dates. Check your OpenAI account's data-retention settings before using it, and only send pages the logbook owner has agreed to.

## Known limitations

- Rows fill in the order flights are sent. Logging out of order breaks date order in the printout.
- The bot doesn't calculate day/night hours itself; the sheet's formulas do.
- Times must be UTC. The bot doesn't convert local times.
- Backfill: a misread that is consistent everywhere (e.g. the same wrong digit in a time, its duration and the page total) passes the checks. Human review is still required.
- Backfill: the model's own "unsure" flags are a hint, not a guarantee. The arithmetic checks are what actually catch errors.
- Backfill: if a month tab's "Totals brought forward" already includes these paper hours, writing them in again counts them twice. Adjust the opening balance before committing.
- Test on a **copy** of the logbook before using the real one.