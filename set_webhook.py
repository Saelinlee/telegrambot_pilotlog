"""
Connect the Telegram bot to your Vercel deployment, or disconnect it.

    py set_webhook.py https://your-app.vercel.app    connect (Telegram sends messages there)
    py set_webhook.py --info                         show where messages are going now
    py set_webhook.py --delete                       disconnect (needed before `py bot.py` locally)

Reads BOT_TOKEN and WEBHOOK_SECRET from .env. The secret must match the one set on Vercel.
"""

import asyncio
import os
import re
import sys

from dotenv import load_dotenv
from telegram import Bot

load_dotenv()


async def main(arg: str):
    token = os.environ.get("BOT_TOKEN")
    secret = os.environ.get("WEBHOOK_SECRET", "")
    if not token:
        raise SystemExit("BOT_TOKEN is missing from .env")

    async with Bot(token) as bot:
        if arg == "--info":
            info = await bot.get_webhook_info()
            print(f"Webhook URL:      {info.url or '(none: bot is in polling mode)'}")
            print(f"Pending messages: {info.pending_update_count}")
            if info.last_error_message:
                print(f"Last error:       {info.last_error_message}")
            return

        if arg == "--delete":
            await bot.delete_webhook()
            print("Webhook removed. The Vercel bot is offline until you set it again; "
                  "`py bot.py` now works locally.")
            return

        if not arg.startswith("https://"):
            raise SystemExit("The URL must start with https://")
        if not re.fullmatch(r"[A-Za-z0-9_-]{16,256}", secret):
            raise SystemExit("WEBHOOK_SECRET must be 16-256 characters of A-Z, a-z, 0-9, _ or -.\n"
                             "Make one with:  py -c \"import secrets; print(secrets.token_urlsafe(32))\"")
        await bot.set_webhook(url=arg.rstrip("/"), secret_token=secret,
                              allowed_updates=["message", "callback_query"])
        print(f"Webhook set to {arg}. Send /start to the bot to test it.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(1)
    asyncio.run(main(sys.argv[1]))
