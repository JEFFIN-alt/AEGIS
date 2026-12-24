import json
from datetime import datetime, timedelta, timezone

import pytest

from aegis.assistant import (
    add_reminder, apply_file_edit, complete_reminder, due_reminders,
    explain_file, google_status, list_reminders, parse_ddg_html, parse_ics,
    parse_reminder, preview_file_edit, read_calendar_events,
    read_email_headers, safe_workspace_path, telegram_poll_once, web_search,
)
from aegis.brain import chat_intent

DDG = '''
<div class="result results_links"><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fai&amp;rut=x">AI <b>News</b></a>
<a class="result__snippet">Latest &amp; greatest</a></div>
<div class="result"><a class="result__a" href="https://example.org/two">Second</a></div>
'''


def test_search_parse_and_intent():
    results = parse_ddg_html(DDG)
    assert results[0] == {"title": "AI News", "url": "https://example.com/ai",
                          "snippet": "Latest & greatest"}
    assert results[1]["url"] == "https://example.org/two"
    r = chat_intent("search latest AI news")
    assert r["proposal"]["type"] == "web_search" and r["proposal"]["query"] == "latest AI news"


def test_web_search_with_fake_opener():
    class Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, n): return DDG.encode()
    assert web_search("ai", opener=lambda req: Resp())[0]["title"] == "AI News"
    with pytest.raises(ValueError):
        web_search("")


def test_reminder_parse_and_store(tmp_path, monkeypatch):
    monkeypatch.setenv("AEGIS_REMINDERS_FILE", str(tmp_path / "r.json"))
    now = datetime(2026, 12, 24, 14, 0, tzinfo=timezone.utc)
    due, what = parse_reminder("remind me in 10 minutes to drink water", now=now)
    assert due == now + timedelta(minutes=10) and what == "drink water"
    due, _ = parse_reminder("remind me tomorrow 9am to call amma", now=now)
    assert (due.day, due.hour) == (25, 9)
    assert parse_reminder("hello") is None
    r = chat_intent("remind me in 5 minutes to stretch")
    assert r["proposal"]["type"] == "reminder_add"
    item = add_reminder("stretch", (now - timedelta(minutes=1)).isoformat())
    assert due_reminders(now=now)[0]["id"] == item["id"]
    assert complete_reminder(item["id"]) and list_reminders() == []


def test_file_explain_edit_diff_and_hash_guard(tmp_path):
    (tmp_path / "note.md").write_text("# Hi\nold line\n", encoding="utf-8")
    info = explain_file(tmp_path, "note.md")
    assert info["lines"] == 2 and "old line" in info["excerpt"]
    prev = preview_file_edit(tmp_path, "note.md", "old line", "new line")
    assert "-old line" in prev["diff"] and "+new line" in prev["diff"]
    with pytest.raises(ValueError):
        apply_file_edit(tmp_path, "note.md", "old line", "new line", "wrong-hash")
    apply_file_edit(tmp_path, "note.md", "old line", "new line", prev["sha256_before"])
    assert "new line" in (tmp_path / "note.md").read_text()
    prev = preview_file_edit(tmp_path, "note.md", "", "appended")
    apply_file_edit(tmp_path, "note.md", "", "appended", prev["sha256_before"])
    assert (tmp_path / "note.md").read_text().endswith("appended\n")
    with pytest.raises(ValueError):
        safe_workspace_path(tmp_path, "../escape.txt")
    assert chat_intent("explain file README.md")["proposal"]["type"] == "file_explain"
    assert chat_intent('edit a.py: replace "x" with "y"')["proposal"]["type"] == "file_edit"
    assert chat_intent("append to a.md: hello")["proposal"]["old"] == ""


def test_email_calendar_intents_and_unconfigured(monkeypatch):
    for var in ("AEGIS_GMAIL_ADDRESS", "AEGIS_GMAIL_APP_PASSWORD",
                "AEGIS_CALENDAR_ICS_URL", "TELEGRAM_BOT_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    assert chat_intent("check my email")["proposal"]["type"] == "email_read"
    assert chat_intent("check my calendar")["proposal"]["type"] == "calendar_read"
    status = google_status()
    assert status["email_configured"] is False and "business" in status["whatsapp"]
    with pytest.raises(RuntimeError, match="ASSISTANT_SETUP"):
        read_email_headers()
    with pytest.raises(RuntimeError, match="ASSISTANT_SETUP"):
        read_calendar_events()


def test_calendar_ics_parse():
    ics = ("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nSUMMARY:TIM deadline\r\n"
           "DTSTART:20270113T033000Z\r\nEND:VEVENT\r\nBEGIN:VEVENT\r\n"
           "SUMMARY:Old event\r\nDTSTART:20200101T000000Z\r\nEND:VEVENT\r\nEND:VCALENDAR")
    events = parse_ics(ics, now=datetime(2026, 12, 24, tzinfo=timezone.utc))
    assert events == [{"summary": "TIM deadline", "start": "2027-01-13T03:30:00+00:00"}]


def test_email_headers_fake_imap(monkeypatch):
    monkeypatch.setenv("AEGIS_GMAIL_ADDRESS", "a@b.c")
    monkeypatch.setenv("AEGIS_GMAIL_APP_PASSWORD", "app-pass")

    class FakeBox:
        def login(self, u, p): assert (u, p) == ("a@b.c", "app-pass")
        def select(self, name, readonly=False): assert readonly
        def search(self, *a): return "OK", [b"1 2"]
        def fetch(self, msg_id, spec):
            return "OK", [(b"x", b"From: Sunfox <hr@sunfox.in>\r\nSubject: Interview\r\nDate: Thu, 24 Dec 2026\r\n")]
        def logout(self): pass

    items = read_email_headers(limit=1, imap_factory=FakeBox)
    assert items[0]["subject"] == "Interview" and "Sunfox" in items[0]["from"]


def test_telegram_poll_allowed_only(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("TELEGRAM_ALLOWED_CHAT_ID", "42")
    sent = []

    class Resp:
        def __init__(self, payload): self.payload = payload
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, n): return json.dumps(self.payload).encode()

    def opener(req):
        if "getUpdates" in req.full_url:
            return Resp({"ok": True, "result": [
                {"update_id": 1, "message": {"text": "hi", "chat": {"id": 42}}},
                {"update_id": 2, "message": {"text": "spam", "chat": {"id": 99}}}]})
        sent.append(json.loads(req.data.decode()))
        return Resp({"ok": True, "result": {}})

    offset = telegram_poll_once(lambda t: f"reply:{t}", opener=opener)
    assert offset == 3 and sent == [{"chat_id": "42", "text": "reply:hi"}]


def test_license_and_voice_ui_present():
    from pathlib import Path
    root = Path(__file__).parents[1]
    assert "MIT License" in (root / "LICENSE").read_text()
    assert "Jeffin Mathew" in (root / "LICENSE").read_text()
    ui = (root / "aegis" / "ui.js").read_text(encoding="utf-8")
    assert "SpeechRecognition" in ui and "speechSynthesis" in ui
    assert "loadReminders" in ui and "/assistant/search" in ui
