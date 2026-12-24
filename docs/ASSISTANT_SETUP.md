# AEGIS Full Assistant — Setup

Chat commands (every action needs your Approve click in the UI):
`search <query>`, `remind me in 10 minutes to <task>`,
`remind me tomorrow 9am to <task>`, `explain file <path>`,
`append to <path>: <text>`, `edit <path>: replace "old" with "new"`
(diff shown, then Confirm apply), `check my email`, `check my calendar`,
`remember <fact>`, `check my project health`. Voice: 🎤 button in Chat
(browser speech recognition, Chrome/Edge; tick "Speak replies" for TTS).

## Web search
Free, no key (DuckDuckGo HTML endpoint, Bing HTML fallback). Honest limits: unofficial endpoint,
can rate-limit; snippets are not verified facts.

## Reminders
Local JSON in the AEGIS app-data folder. Due reminders show in the Chat
panel (checked every minute while the UI is open). No phone push.

## Email (read-only)
1. Google Account → Security → 2-Step Verification → App passwords →
   create one for "AEGIS".
2. Set env vars (never type them into AEGIS):
   `setx AEGIS_GMAIL_ADDRESS "you@gmail.com"`
   `setx AEGIS_GMAIL_APP_PASSWORD "xxxx xxxx xxxx xxxx"`
3. Restart AEGIS, say `check my email`, approve. Headers only.
   AEGIS never sends email.

## Calendar (read-only)
1. Google Calendar → Settings → your calendar → "Secret address in
   iCal format" → copy the URL (treat it like a password).
2. `setx AEGIS_CALENDAR_ICS_URL "https://calendar.google.com/calendar/ical/.../basic.ics"`
3. Restart, say `check my calendar`, approve.

## Telegram
1. Message @BotFather → /newbot → copy the token.
2. `setx TELEGRAM_BOT_TOKEN "123456:ABC..."`
3. Message your bot once, then get your chat id from
   `https://api.telegram.org/bot<TOKEN>/getUpdates` and set
   `setx TELEGRAM_ALLOWED_CHAT_ID "<id>"` (only you get answers).
4. Run the bridge in a terminal: `python -m aegis.telegram_bridge`
   Chat works from Telegram; proposal actions still need approval in
   the AEGIS UI — Telegram can never approve.

## WhatsApp — honest status
Not available. The official WhatsApp Business API needs Meta business
verification, a dedicated business number and template approval; unofficial
automation hacks risk your number being banned. Use Telegram instead.
