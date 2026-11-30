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

import bot

WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "")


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

    if scope["method"] == "GET":   # open the URL in a browser to check it's deployed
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

    application = bot.build_application()
    try:
        async with application:
            await application.process_update(Update.de_json(data, application.bot))
    except Exception:
        # Still answer 200: otherwise Telegram keeps re-sending the same message.
        logging.exception("Failed to process update")
    return await _reply(send, 200, "ok")
