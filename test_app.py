"""The Vercel webhook entry point (app.py)."""
import asyncio
import json

import pytest

import app as webhook
import bot


def call(method="POST", body=b"{}", secret=None):
    headers = [(b"x-telegram-bot-api-secret-token", secret.encode())] if secret is not None else []
    scope = {"type": "http", "method": method, "headers": headers}
    sent = []

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(msg):
        sent.append(msg)

    asyncio.run(webhook.app(scope, receive, send))
    return sent[0]["status"], sent[1]["body"].decode()


@pytest.fixture
def processed(monkeypatch):
    monkeypatch.setattr(webhook, "WEBHOOK_SECRET", "s" * 20)
    seen = []

    class FakeApp:
        bot = None

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            pass

        async def process_update(self, update):
            seen.append(update)

    monkeypatch.setattr(bot, "build_application", lambda: FakeApp())
    monkeypatch.setattr(webhook, "_bot", bot)
    for k in webhook.REQUIRED:
        monkeypatch.setenv(k, '{"client_email": "x", "private_key": "y"}' if k == "GOOGLE_CREDS" else "set")
    monkeypatch.setattr(webhook.Update, "de_json", staticmethod(lambda data, b: data))
    return seen


def test_get_is_health_check(processed):
    assert call("GET") == (200, "Logbook bot is running.")


def test_missing_or_wrong_secret_rejected(processed):
    assert call(secret=None)[0] == 401
    assert call(secret="wrong")[0] == 401
    assert processed == []


def test_valid_update_processed(processed):
    status, _ = call(body=json.dumps({"update_id": 1}).encode(), secret="s" * 20)
    assert status == 200 and processed == [{"update_id": 1}]


def test_no_secret_configured_rejects_everything(processed, monkeypatch):
    monkeypatch.setattr(webhook, "WEBHOOK_SECRET", "")
    assert call(secret="")[0] == 401


def test_bad_json(processed):
    assert call(body=b"not json", secret="s" * 20)[0] == 400


def test_handler_crash_still_returns_200(processed, monkeypatch):
    async def boom(self, update):
        raise RuntimeError("sheet down")
    monkeypatch.setattr(type(bot.build_application()), "process_update", boom)
    assert call(secret="s" * 20)[0] == 200


def test_get_reports_missing_settings(processed, monkeypatch):
    monkeypatch.delenv("SHEET_ID")
    status, text = call("GET")
    assert status == 500 and "SHEET_ID is not set" in text


def test_get_reports_creds_given_as_file_name(processed, monkeypatch):
    monkeypatch.setenv("GOOGLE_CREDS", "service_account.json")
    status, text = call("GET")
    assert status == 500 and "whole CONTENT" in text


def test_get_reports_broken_json_without_leaking_it(processed, monkeypatch):
    monkeypatch.setenv("GOOGLE_CREDS", '{"client_email": "x", "private_key": "SECRET-KEY"')
    status, text = call("GET")
    assert status == 500 and "isn't valid JSON" in text and "SECRET-KEY" not in text


def test_get_reports_bot_start_failure(processed, monkeypatch):
    monkeypatch.setattr(webhook, "_bot", None)

    def boom():
        raise SystemExit("Google key file not found")
    monkeypatch.setattr(webhook, "load_bot", boom)
    status, text = call("GET")
    assert status == 500 and "Starting the bot failed: SystemExit" in text
