"""
Read a photo of a handwritten paper logbook page into structured rows.

One vision call to OpenAI with a strict JSON schema: photo in, rows out.
The model only transcribes. All checking happens afterwards in bot.py.
"""

import base64
import json
import os

from openai import OpenAI

_client = None


def _get_client() -> OpenAI:
    global _client
    if _client is None:
        _client = OpenAI()   # reads OPENAI_API_KEY from the environment
    return _client


def _text(desc: str) -> dict:
    return {"type": ["string", "null"], "description": desc}


TIME_FIELD = "Exactly as written, as H:MM (e.g. 2:03). null if the cell is blank."

ROW_FIELDS = {
    "date": _text("Date exactly as written, e.g. 3/4 or 03-Apr. null if blank."),
    "aircraft_type": _text("Aircraft type, e.g. A320 NEO."),
    "marking": _text("Registration, e.g. 9V-NCM."),
    "captain": _text("Captain's name in capitals."),
    "capacity": _text("Holder's operating capacity, e.g. P1 U/S or P2."),
    "from": _text("Departure airport code."),
    "to": _text("Arrival airport code."),
    "departure": _text("Departure time as HH:MM (24h)."),
    "arrival": _text("Arrival time as HH:MM (24h)."),
    "day_in_charge": _text(TIME_FIELD),
    "day_second": _text(TIME_FIELD),
    "night_in_charge": _text(TIME_FIELD),
    "night_second": _text(TIME_FIELD),
    "remarks": _text("Remarks column, e.g. flight number. null if blank."),
    "unclear_fields": {
        "type": "array",
        "items": {"type": "string"},
        "description": "Names of fields in this row you could not read with confidence.",
    },
}

TOTAL_FIELDS = {k: _text(TIME_FIELD) for k in
                ("day_in_charge", "day_second", "night_in_charge", "night_second")}

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "year_on_page": _text("Year if written anywhere on the page, e.g. 2019. null if not shown."),
        "rows": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": ROW_FIELDS,
                "required": list(ROW_FIELDS),
            },
        },
        "page_totals": {
            "type": "object",
            "additionalProperties": False,
            "description": "The handwritten 'total this page' row. All null if there is none.",
            "properties": TOTAL_FIELDS,
            "required": list(TOTAL_FIELDS),
        },
    },
    "required": ["year_on_page", "rows", "page_totals"],
}

PROMPT = """You transcribe handwritten pages from an airline pilot's paper logbook.

Columns, left to right: DATE | AIRCRAFT TYPE | MARKING | CAPTAIN | HOLDER'S OPERATING CAPACITY |
FROM | TO | DEPARTURE | ARRIVAL | DAY IN CHARGE | DAY SECOND | NIGHT IN CHARGE | NIGHT SECOND | REMARKS.

Rules:
- One entry per flight row, top to bottom. Skip blank rows.
- Skip 'totals brought forward' and 'totals carried forward' rows. Put the 'total this page'
  row in page_totals, not in rows.
- Transcribe what is written. Do not correct, calculate or guess.
- If a cell has a ditto mark (" or 〃) or is left blank under a value that clearly continues
  (common for date, type, marking and captain), copy the value from the row above.
- If you cannot read a value confidently, give your best reading and list the field name in
  unclear_fields. If it is completely illegible, use null and list it.
- Times are 24-hour. Write clock times as HH:MM and durations as H:MM."""


def read_page(image: bytes, mime: str = "image/jpeg", hint: str = "") -> dict:
    """Return {"year_on_page", "rows": [...], "page_totals": {...}} for one page photo."""
    model = os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
    b64 = base64.b64encode(image).decode()
    note = f"Extra information from the pilot: {hint}" if hint else "Transcribe this page."

    resp = _get_client().chat.completions.create(
        model=model,
        temperature=0,
        messages=[
            {"role": "system", "content": PROMPT},
            {"role": "user", "content": [
                {"type": "text", "text": note},
                {"type": "image_url",
                 "image_url": {"url": f"data:{mime};base64,{b64}", "detail": "high"}},
            ]},
        ],
        response_format={
            "type": "json_schema",
            "json_schema": {"name": "logbook_page", "strict": True, "schema": SCHEMA},
        },
    )
    msg = resp.choices[0].message
    if getattr(msg, "refusal", None):
        raise ValueError(f"The model declined to read the image: {msg.refusal}")
    return json.loads(msg.content)
