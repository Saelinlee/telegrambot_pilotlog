# End-to-end test checklist

Use a **copy** of the logbook (Drive → File → Make a copy) and put the copy's ID in `.env`.
For each case, send the message and check the reply and the sheet.

## Daily logging (`/log`)

| # | Send | Expect |
|---|---|---|
| 1 | `/start` (first ever, with an empty Users tab) | "You're the owner"; your ID appears in Users with role `owner` |
| 2 | `/log 3-Apr-26 \| 9V-NCM \| KHOR YONG KOK \| P1 U/S \| WSSS \| VVTS \| 2303 \| 0106` → ✅ | Summary shows block time 2:03. Row written in the APR 26 block; K–N show 2:03 day in charge |
| 3 | Same message again → ✅ | "Already logged". No new row |
| 4 | A flight 07:00–11:06 as P2 → ✅ | Split across day second and night second, as the sheet formulas calculate |
| 5 | Any flight → ❌ | "Cancelled". Nothing written |
| 6 | Time `2460` | Error about the time. Nothing written |
| 7 | Marking `9V-XXX` | "isn't in the Remarks tab" |
| 8 | A flight dated in a month with no block | Saved to Pending |
| 9 | Add that month's block, send `/retry` | "Written: 1"; Pending is empty |
| 10 | Fill a block until it's full, then one more | "block is full". The TOTAL CARRIED FORWARD row is untouched |
| 11 | A note as the 9th field | Note appears in the Notes tab, not on Masterfile |
| 12 | From a second Telegram account, send `/start` | Shows its ID and "not on the list". It does **not** become owner |
| 12b | From the second account, `/log` and `/add 123` | "Not authorised" / "Only the owner can add users" |
| 12c | From the owner, `/add <second ID>`, then `/log` from the second account | Works immediately |
| 12d | From the owner, `/remove <second ID>` | Second account gets "Not authorised" again |

## Backfill (paper pages)

| # | Do | Expect |
|---|---|---|
| 13 | Send a clear page as a **File**, caption `2019` | Summary; rows appear in the Backfill tab |
| 14 | Same page as a compressed **Photo** | Works, plus a tip to send as File. Compare accuracy with case 13 |
| 15 | A page with no year anywhere, no caption | Rows flagged "has no year" |
| 16 | Edit one Backfill arrival time so it no longer matches the written hours, set Status OK, `/commit` | Status becomes "REVIEW: written time … ≠ dep–arr …". Nothing written |
| 17 | `/commit` on correct OK rows | Status → WRITTEN; rows in the right month block |
| 18 | `/commit` again | "No rows with Status OK"; nothing duplicated |

## Print check

Print-preview Masterfile after the tests. The layout, page breaks and totals should look exactly as before.

## Accuracy measurement (for backfill)

1. Pick 5–10 real pages. Type the correct values for every row into a spreadsheet by hand.
2. Run each page through the bot and copy the Backfill output next to your answers.
3. For each field (date, tail, times, captain...), count how many were read correctly.
4. Count how many wrong values the checks flagged versus how many slipped through as OK.

The last number matters most: a wrong value marked OK is the failure that reaches the record.
