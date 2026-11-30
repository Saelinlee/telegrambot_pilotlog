"""
Webhook entry point for Vercel (or any host that runs ASGI apps).

Telegram sends each new message to https://<your-app>.vercel.app as a POST request.
This file checks the request really came from Telegram (secret header), hands the message
to the same handlers bot.py uses, and replies 200. Nothing runs between messages.

Local testing doesn't need this file: run `py bot.py` instead (after `py set_webhook.py --delete`).
"""

import hmac
import json
import logging
import os

from telegram import Update

WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "")
REQUIRED = ["BOT_TOKEN", "SHEET_ID", "ALLOWED_USERS", "WEBHOOK_SECRET", "GOOGLE_CREDS"]

_bot = None


def load_bot():
    """Import bot.py on first use, so a bad setting shows up as a readable message
    instead of crashing the whole function (Vercel's FUNCTION_INVOCATION_FAILED)."""
    global _bot
    if _bot is None:
        import bot
        _bot = bot
    return _bot


def diagnose() -> list:
    """Problems with the deployment's settings. Never includes secret values."""
    problems = [f"{k} is not set in Vercel → Settings → Environment Variables"
                for k in REQUIRED if not os.environ.get(k, "").strip()]
    creds = os.environ.get("GOOGLE_CREDS", "").strip()
    if creds and not creds.startswith("{"):
        problems.append("GOOGLE_CREDS must be the whole CONTENT of service_account.json "
                        "(starting with {), not the file name. The key file isn't uploaded to Vercel.")
    elif creds:
        try:
            info = json.loads(creds, strict=False)
            missing = [k for k in ("client_email", "private_key") if k not in info]
            if missing:
                problems.append(f"GOOGLE_CREDS JSON is missing {', '.join(missing)}: paste the whole file")
        except ValueError as e:
            problems.append(f"GOOGLE_CREDS isn't valid JSON ({e.msg} at character {e.pos}). "
                            f"Copy the whole file again, from the first {{ to the last }}.")
    if not problems:
        try:
            load_bot()
        except BaseException as e:   # bot.py raises SystemExit for a missing key file
            name = type(e).__name__
            hint = {"SpreadsheetNotFound": "SHEET_ID is wrong, or the sheet isn't shared with the "
                                           "service account's client_email as Editor",
                    "APIError": "Google refused: check the Sheets and Drive APIs are enabled and the "
                                "sheet is shared with the service account",
                    "ModuleNotFoundError": "a package is missing: check requirements.txt is in the repo"}
            problems.append(f"Starting the bot failed: {name}: {str(e)[:200]}"
                            + (f"\n  → {hint[name]}" if name in hint else ""))
    return problems


async def _body(receive) -> bytes:
    data, more = b"", True
    while more:
        msg = await receive()
        data += msg.get("body", b"")
        more = msg.get("more_body", False)
    return data


async def _reply(send, status: int, text: str):
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"text/plain; charset=utf-8")]})
    await send({"type": "http.response.body", "body": text.encode()})


async def app(scope, receive, send):
    if scope["type"] == "lifespan":
        while True:
            msg = await receive()
            if msg["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif msg["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return
    if scope["type"] != "http":
        return

    if scope["method"] == "GET":   # open the URL in a browser to check the deployment
        problems = diagnose()
        if problems:
            logging.error("Setup problems: %s", problems)
            return await _reply(send, 500, "Logbook bot can't start:\n\n- " + "\n- ".join(problems))
        return await _reply(send, 200, "Logbook bot is running.")
    if scope["method"] != "POST":
        return await _reply(send, 405, "Method not allowed")

    # Only Telegram knows the secret (set with set_webhook.py). Without this check, anyone
    # could POST a fake message with your user ID and write into the logbook.
    headers = dict(scope.get("headers") or [])
    token = headers.get(b"x-telegram-bot-api-secret-token", b"").decode()
    if not WEBHOOK_SECRET or not hmac.compare_digest(token, WEBHOOK_SECRET):
        return await _reply(send, 401, "Unauthorized")

    try:
        data = json.loads(await _body(receive))
    except ValueError:
        return await _reply(send, 400, "Bad request")

    try:
        application = load_bot().build_application()
        async with application:
            await application.process_update(Update.de_json(data, application.bot))
    except (Exception, SystemExit):
        # Still answer 200: otherwise Telegram keeps re-sending the same message.
        logging.exception("Failed to process update")
    return await _reply(send, 200, "ok")