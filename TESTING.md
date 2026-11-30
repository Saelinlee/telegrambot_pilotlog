# End-to-end test checklist

Use a **copy** of the logbook (Drive → File → Make a copy) and put the copy's ID in `.env`.
For each case, send the message and check the reply and the sheet.

## Daily logging (`/log`)

| # | Send | Expect |
|---|---|---|
| 1 | `/start` with your ID in ALLOWED_USERS | Your Telegram ID and the help text |
| 2 | `/log 3-Apr-26 \| 9V-NCM \| KHOR YONG KOK \| P1 U/S \| WSSS \| VVTS \| 2303 \| 0106` → ✅ | Summary shows block time 2:03. Row written in the APR 26 tab; K–N show 2:03 day in charge |
| 3 | Same message again → ✅ | "Already logged". No new row |
| 4 | A flight 07:00–11:06 as P2 → ✅ | Split across day second and night second, as the sheet formulas calculate |
| 5 | Any flight → ❌ | "Cancelled". Nothing written |
| 6 | Time `2460` | Error about the time. Nothing written |
| 7 | Marking `9V-XXX` | "isn't in the Remarks tab" |
| 8 | A flight dated in a month with no tab | "No … tab yet"; saved to Pending |
| 9 | Duplicate a month tab, rename it, clear B–J, send `/retry` | "Written: 1"; Pending is empty |
| 10 | Fill a tab until it's full, then one more | "is full". The TOTAL CARRIED FORWARD row is untouched |
| 10b | A tab with two printed pages | The first page fills first, then the second page after its headers |
| 10c | Break a brought-forward link, run `py check_setup.py` | It names the cell and the expected formula |
| 11 | A note as the 9th field | Note appears in the Notes tab, not on the month tab |
| 12 | From a Telegram account **not** in ALLOWED_USERS, send `/start` | Shows its ID and "don't have access yet" |
| 12b | From that account, send `/log ...` | "Not authorised". Nothing written |
| 12c | Add its ID to `.env`, restart the bot, send `/log` again | Works |

## One-message logging

| # | Send / tap | Expect |
|---|---|---|
| C1 | `/start` | ✈️ Log flight button appears under the text box |
| C2 | Tap ✈️ Log flight | The format guide with an example |
| C3 | `3/11 NCM P1 WSSS-VVTS 2303-0106 Khor Yong Kok` | Summary: `3-Nov 23:03 → 4-Nov 01:06`, 2 h 03 min, Day 2:03 · Night 0:00, Save/Edit/Cancel |
| C4 | ✅ Save | "Saved · Logged in NOV 26, row …"; row in the sheet, K shows 2:03 |
| C5 | ➕ Next sector, then `P2 0208-0406` | Summary for VVTS → WSSS on 4-Nov |
| C6 | `NCM P1 WSSS-VVTS` | Lists what it got; "Still need: times, captain's name" |
| C7 | Then `2303-0106 Khor` | Full summary |
| C8 | On a summary, ✏️ Edit, then `P2` | Summary updates to P2 |
| C9 | Times swapped: `0106-2303` | ⚠️ "21 h 57 min is unusually long" |
| C10 | Route `WSSS-WSSS` | "Please fix … same airport"; no Save button |
| C11 | Save the same flight twice | "Already logged"; one row only |
| C12 | Tap Save on an older summary | "This message is out of date" |
| C13 | Check the sheet's tab list | `Drafts` exists and is hidden |

## Backfill (paper pages)

| # | Do | Expect |
|---|---|---|
| 13 | Send a clear page as a **File**, caption `2019` | Summary; rows appear in the Backfill tab |
| 14 | Same page as a compressed **Photo** | Works, plus a tip to send as File. Compare accuracy with case 13 |
| 15 | A page with no year anywhere, no caption | Rows flagged "has no year" |
| 16 | Edit one Backfill arrival time so it no longer matches the written hours, set Status OK, `/commit` | Status becomes "REVIEW: written time … ≠ dep–arr …". Nothing written |
| 17 | `/commit` on correct OK rows | Status → WRITTEN; rows in the right month tab |
| 18 | `/commit` again | "No rows with Status OK"; nothing duplicated |

## Vercel (webhook)

| # | Do | Expect |
|---|---|---|
| 19 | Open the Vercel URL in a browser | "Logbook bot is running." |
| 20 | `py set_webhook.py https://...`, then `/start` | The bot replies, served by Vercel (check Vercel → Logs) |
| 21 | `/log ...` → ✅ | Same result as case 2 |
| 22 | Tap ✅ twice quickly | Second tap does nothing or says "Already logged". One row only |
| 23 | Delete your `/log` message, then tap ✅ on the bot's reply | "Couldn't find the original /log message" |
| 24 | `py bot.py` while the webhook is set | Refuses to start and explains why |
| 25 | `py set_webhook.py --info` | Shows the URL and no recent errors |

## Print check

Print-preview each month tab you used. The layout, page breaks and totals should look exactly as before.

## Accuracy measurement (for backfill)

1. Pick 5–10 real pages. Type the correct values for every row into a spreadsheet by hand.
2. Run each page through the bot and copy the Backfill output next to your answers.
3. For each field (date, tail, times, captain...), count how many were read correctly.
4. Count how many wrong values the checks flagged versus how many slipped through as OK.

The last number matters most: a wrong value marked OK is the failure that reaches the record.