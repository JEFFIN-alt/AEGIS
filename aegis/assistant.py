"""Full-assistant tools: web search, reminders, files, Google read-only, Telegram.

Approval rule: chat only creates proposal cards. Every function here runs
only after the user clicks Approve in the UI (or runs a CLI themselves).
Secrets come from environment variables only, never from code or the UI.
"""
from __future__ import annotations

import base64
import difflib
import hashlib
import html as html_mod
import imaplib
import json
import os
import re
import secrets
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from email.header import decode_header
from pathlib import Path

from .appdata import get_app_data_dir

# ---------------------------------------------------------------- web search
# DuckDuckGo HTML endpoint: free, no key. Honest limits: unofficial endpoint,
# can rate-limit or change markup; results are snippets, not verified facts.

def parse_ddg_html(page: str, limit: int = 5) -> list[dict]:
    results = []
    blocks = re.split(r'class="result[ "]', page)[1:]
    for block in blocks:
        m = re.search(r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
        if not m:
            continue
        url = html_mod.unescape(m.group(1))
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query)
        if "uddg" in qs:
            url = qs["uddg"][0]
        title = html_mod.unescape(re.sub(r"<[^>]+>", "", m.group(2))).strip()
        sn = re.search(r'class="result__snippet"[^>]*>(.*?)</a>', block, re.S)
        snippet = html_mod.unescape(re.sub(r"<[^>]+>", "", sn.group(1))).strip() if sn else ""
        if title and url.startswith("http"):
            results.append({"title": title, "url": url, "snippet": snippet[:300]})
        if len(results) >= limit:
            break
    return results


def parse_bing_html(page: str, limit: int = 5) -> list[dict]:
    results = []
    for block in re.split(r'class="b_algo"', page)[1:]:
        m = re.search(r'<h2[^>]*><a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
        if not m:
            continue
        url = html_mod.unescape(m.group(1))
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        if "u" in qs and qs["u"][0].startswith("a1"):
            try:
                url = base64.urlsafe_b64decode(qs["u"][0][2:] + "==").decode()
            except Exception:
                pass
        title = html_mod.unescape(re.sub(r"<[^>]+>", "", m.group(2))).strip()
        sn = re.search(r"<p[^>]*>(.*?)</p>", block, re.S)
        snippet = html_mod.unescape(re.sub(r"<[^>]+>", "", sn.group(1))).strip() if sn else ""
        if title and url.startswith("http"):
            results.append({"title": title, "url": url, "snippet": snippet[:300]})
        if len(results) >= limit:
            break
    return results


def web_search(query: str, limit: int = 5, opener=None) -> list[dict]:
    """Free, no key: DuckDuckGo first, Bing HTML fallback (DDG blocks some IPs)."""
    query = " ".join(query.split())
    if not query or len(query) > 200:
        raise ValueError("Search query must be 1-200 characters")
    open_fn = opener or (lambda r: urllib.request.urlopen(r, timeout=15))
    engines = [
        ("https://html.duckduckgo.com/html/?q=" + urllib.parse.quote_plus(query), parse_ddg_html),
        ("https://www.bing.com/search?q=" + urllib.parse.quote_plus(query), parse_bing_html),
    ]
    errors = []
    for url, parser in engines:
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AEGIS local assistant"})
        try:
            with open_fn(req) as resp:
                page = resp.read(1_500_000).decode("utf-8", errors="ignore")
            results = parser(page, limit)
            if results:
                return results
            errors.append("no results parsed")
        except Exception as exc:
            errors.append(type(exc).__name__)
    raise RuntimeError("Web search unavailable (" + ", ".join(errors) + "). "
                       "Free search endpoints may be rate-limiting; try again later.")


# ------------------------------------------------------------------ reminders

def reminders_file() -> Path:
    override = os.getenv("AEGIS_REMINDERS_FILE")
    return Path(override).expanduser() if override else get_app_data_dir() / "reminders.json"


def _load_reminders() -> list[dict]:
    path = reminders_file()
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save_reminders(items: list[dict]) -> None:
    path = reminders_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(items, indent=2), encoding="utf-8")


def parse_reminder(text: str, now: datetime | None = None) -> tuple[datetime, str] | None:
    """Parse: 'remind me in 10 minutes to X', 'remind me tomorrow 9am to X',
    'remind me at 18:30 to X', 'remind me 2027-01-13 09:00 to X'."""
    now = now or datetime.now().astimezone()
    m = re.match(r"remind me (?:in (\d+) (minute|minutes|min|hour|hours|hr|day|days) |"
                 r"(tomorrow)(?: (\d{1,2})(?::(\d{2}))?\s*(am|pm)?)? |"
                 r"at (\d{1,2}):(\d{2}) |"
                 r"(\d{4}-\d{2}-\d{2})[ T](\d{1,2}):(\d{2}) )to (.+)$",
                 text.strip(), re.I)
    if not m:
        return None
    amount, unit, tomorrow, th, tm, ampm, ah, amin, date, dh, dmin, what = m.groups()
    what = what.strip()
    if amount:
        delta = {"minute": "minutes", "minutes": "minutes", "min": "minutes",
                 "hour": "hours", "hours": "hours", "hr": "hours",
                 "day": "days", "days": "days"}[unit.lower()]
        due = now + timedelta(**{delta: int(amount)})
    elif tomorrow:
        hour = int(th) if th else 9
        if ampm and ampm.lower() == "pm" and hour < 12:
            hour += 12
        if ampm and ampm.lower() == "am" and hour == 12:
            hour = 0
        due = (now + timedelta(days=1)).replace(hour=hour, minute=int(tm or 0), second=0, microsecond=0)
    elif ah:
        due = now.replace(hour=int(ah), minute=int(amin), second=0, microsecond=0)
        if due <= now:
            due += timedelta(days=1)
    else:
        due = datetime.fromisoformat(f"{date}T{int(dh):02d}:{dmin}").replace(tzinfo=now.tzinfo)
    return due, what


def add_reminder(text: str, due_iso: str) -> dict:
    text = " ".join(text.split())
    if not text or len(text) > 300:
        raise ValueError("Reminder text must be 1-300 characters")
    due = datetime.fromisoformat(due_iso)
    if due.tzinfo is None:
        due = due.replace(tzinfo=datetime.now().astimezone().tzinfo)
    item = {"id": secrets.token_hex(6), "text": text,
            "due_at": due.isoformat(), "done": False,
            "created_at": datetime.now(timezone.utc).isoformat()}
    items = _load_reminders()
    items.append(item)
    _save_reminders(items)
    return item


def list_reminders(include_done: bool = False) -> list[dict]:
    items = [r for r in _load_reminders() if include_done or not r.get("done")]
    return sorted(items, key=lambda r: r["due_at"])


def due_reminders(now: datetime | None = None) -> list[dict]:
    now = now or datetime.now().astimezone()
    out = []
    for r in list_reminders():
        due = datetime.fromisoformat(r["due_at"])
        if due <= now:
            out.append({**r, "overdue": True})
    return out


def complete_reminder(reminder_id: str) -> bool:
    items = _load_reminders()
    found = False
    for r in items:
        if r["id"] == reminder_id:
            r["done"] = True
            found = True
    if found:
        _save_reminders(items)
    return found


# ---------------------------------------------------------------------- files

def safe_workspace_path(root: Path, rel: str) -> Path:
    if not rel or len(rel) > 300:
        raise ValueError("File path required")
    target = (root / rel).resolve()
    if root.resolve() not in target.parents and target != root.resolve():
        raise ValueError("Path escapes the workspace")
    if any(part in {".git", "__pycache__", "venv", ".venv"} for part in target.parts):
        raise ValueError("That path is not accessible")
    return target


def explain_file(root: Path, rel: str) -> dict:
    path = safe_workspace_path(root, rel)
    if not path.is_file():
        raise ValueError(f"File not found: {rel}")
    data = path.read_bytes()
    if len(data) > 2_000_000:
        raise ValueError("File too large to explain (2 MB limit)")
    text = data.decode("utf-8", errors="replace")
    lines = text.splitlines()
    return {"path": rel, "bytes": len(data), "lines": len(lines),
            "excerpt": "\n".join(lines[:120])[:6000],
            "sha256": hashlib.sha256(data).hexdigest()}


def preview_file_edit(root: Path, rel: str, old: str, new: str) -> dict:
    path = safe_workspace_path(root, rel)
    if not path.is_file():
        raise ValueError(f"File not found: {rel}")
    text = path.read_text(encoding="utf-8", errors="replace")
    if old:
        if text.count(old) != 1:
            raise ValueError(f"Text to replace must occur exactly once (found {text.count(old)})")
        updated = text.replace(old, new, 1)
    else:  # append mode
        updated = text + ("" if text.endswith("\n") or not text else "\n") + new + "\n"
    diff = "\n".join(difflib.unified_diff(text.splitlines(), updated.splitlines(),
                                          fromfile=rel, tofile=rel + " (proposed)", lineterm=""))
    return {"path": rel, "diff": diff[:8000],
            "sha256_before": hashlib.sha256(text.encode()).hexdigest()}


def apply_file_edit(root: Path, rel: str, old: str, new: str, sha256_before: str) -> dict:
    path = safe_workspace_path(root, rel)
    text = path.read_text(encoding="utf-8", errors="replace")
    if hashlib.sha256(text.encode()).hexdigest() != sha256_before:
        raise ValueError("File changed since preview. Preview again before applying.")
    preview_file_edit(root, rel, old, new)  # re-validate exactly-once
    updated = text.replace(old, new, 1) if old else \
        text + ("" if text.endswith("\n") or not text else "\n") + new + "\n"
    path.write_text(updated, encoding="utf-8")
    return {"path": rel, "applied": True,
            "sha256_after": hashlib.sha256(updated.encode()).hexdigest()}


# ------------------------------------------------------- Google (read-only)
# Email: Gmail IMAP with an App Password (env only). Calendar: secret iCal
# URL from Google Calendar settings (env only). No sending, ever, from here.

def google_status() -> dict:
    return {
        "email_configured": bool(os.getenv("AEGIS_GMAIL_ADDRESS")
                                 and os.getenv("AEGIS_GMAIL_APP_PASSWORD")),
        "calendar_configured": bool(os.getenv("AEGIS_CALENDAR_ICS_URL")),
        "telegram_configured": bool(os.getenv("TELEGRAM_BOT_TOKEN")),
        "whatsapp": "not available: official WhatsApp API needs Meta business "
                    "verification + a business number. See docs/ASSISTANT_SETUP.md",
    }


def _decode(value: str | None) -> str:
    if not value:
        return ""
    parts = decode_header(value)
    return "".join(p.decode(enc or "utf-8", errors="ignore") if isinstance(p, bytes) else p
                   for p, enc in parts).strip()


def read_email_headers(limit: int = 10, imap_factory=None) -> list[dict]:
    address = os.getenv("AEGIS_GMAIL_ADDRESS")
    password = os.getenv("AEGIS_GMAIL_APP_PASSWORD")
    if not address or not password:
        raise RuntimeError("Email not set up. Set AEGIS_GMAIL_ADDRESS and "
                           "AEGIS_GMAIL_APP_PASSWORD (Gmail App Password). "
                           "See docs/ASSISTANT_SETUP.md")
    factory = imap_factory or (lambda: imaplib.IMAP4_SSL("imap.gmail.com", 993))
    box = factory()
    try:
        box.login(address, password)
        box.select("INBOX", readonly=True)
        _typ, data = box.search(None, "ALL")
        ids = data[0].split()[-limit:][::-1]
        out = []
        for msg_id in ids:
            _typ, fetched = box.fetch(msg_id, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])")
            raw = fetched[0][1].decode("utf-8", errors="ignore") if fetched and fetched[0] else ""
            fields = {}
            for line in raw.splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    fields[k.strip().lower()] = _decode(v.strip())
            out.append({"from": fields.get("from", ""), "subject": fields.get("subject", ""),
                        "date": fields.get("date", "")})
        return out
    finally:
        try:
            box.logout()
        except Exception:
            pass


def parse_ics(text: str, now: datetime | None = None, limit: int = 10) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    unfolded = re.sub(r"\r?\n[ \t]", "", text)
    events = []
    for block in re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", unfolded, re.S):
        summary = re.search(r"^SUMMARY:(.*)$", block, re.M)
        start = re.search(r"^DTSTART[^:]*:(.*)$", block, re.M)
        if not summary or not start:
            continue
        raw = start.group(1).strip()
        try:
            if raw.endswith("Z"):
                when = datetime.strptime(raw, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
            elif "T" in raw:
                when = datetime.strptime(raw, "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
            else:
                when = datetime.strptime(raw, "%Y%m%d").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if when >= now - timedelta(hours=12):
            events.append({"summary": summary.group(1).strip(), "start": when.isoformat()})
    return sorted(events, key=lambda e: e["start"])[:limit]


def read_calendar_events(limit: int = 10, opener=None) -> list[dict]:
    url = os.getenv("AEGIS_CALENDAR_ICS_URL")
    if not url:
        raise RuntimeError("Calendar not set up. Set AEGIS_CALENDAR_ICS_URL to your "
                           "Google Calendar secret iCal address. See docs/ASSISTANT_SETUP.md")
    if not url.startswith("https://"):
        raise RuntimeError("AEGIS_CALENDAR_ICS_URL must be https")
    open_fn = opener or (lambda r: urllib.request.urlopen(r, timeout=15))
    try:
        with open_fn(urllib.request.Request(url)) as resp:
            text = resp.read(2_000_000).decode("utf-8", errors="ignore")
    except Exception as exc:
        raise RuntimeError(f"Calendar fetch failed ({type(exc).__name__})") from exc
    return parse_ics(text, limit=limit)


# ------------------------------------------------------------------- Telegram
# Bot token from env. Relay only: actions still need approval in the UI.

def telegram_api(method: str, payload: dict | None = None, opener=None) -> dict:
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        raise RuntimeError("Telegram not set up. Set TELEGRAM_BOT_TOKEN (from @BotFather). "
                           "See docs/ASSISTANT_SETUP.md")
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = json.dumps(payload or {}).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    open_fn = opener or (lambda r: urllib.request.urlopen(r, timeout=35))
    with open_fn(req) as resp:
        result = json.loads(resp.read(1_000_000).decode())
    if not result.get("ok"):
        raise RuntimeError(f"Telegram API error: {result.get('description', 'unknown')}")
    return result["result"]


def telegram_send(chat_id: str, text: str, opener=None) -> dict:
    return telegram_api("sendMessage", {"chat_id": chat_id, "text": text[:4000]}, opener=opener)


def telegram_poll_once(responder, offset: int | None = None, opener=None) -> int | None:
    """One getUpdates round. responder(text) -> reply text. Only the allowed
    chat id (env TELEGRAM_ALLOWED_CHAT_ID) is answered, if set."""
    updates = telegram_api("getUpdates", {"offset": offset, "timeout": 0}, opener=opener)
    allowed = os.getenv("TELEGRAM_ALLOWED_CHAT_ID")
    next_offset = offset
    for update in updates:
        next_offset = update["update_id"] + 1
        message = update.get("message") or {}
        text = message.get("text", "").strip()
        chat_id = str((message.get("chat") or {}).get("id", ""))
        if not text or not chat_id:
            continue
        if allowed and chat_id != allowed:
            continue
        telegram_send(chat_id, responder(text), opener=opener)
    return next_offset
