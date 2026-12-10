# Job Alert Bot (Telegram) - button-driven, multi-user, runs in the cloud

* **worker/** - Cloudflare Worker (free). Answers every Telegram tap/message instantly: skills, experience and
  location pickers with buttons (or type your own), pause/resume/delete. Stores users in D1.
* **bot.py** - runs on GitHub Actions every 30 min. Reads users from the Worker, fetches LIVE openings from company
  career feeds (Greenhouse/Lever/Ashby list only open roles), matches whole-word skills + experience + location,
  sends each NEW job with an Apply button.

Deploy once: `powershell -ExecutionPolicy Bypass -File worker\deploy.ps1`
Add companies: edit companies.json (slug from boards.greenhouse.io/<slug>, jobs.lever.co/<slug>, jobs.ashbyhq.com/<slug>).
Test matching locally: `python bot.py --dry` (uses sample_users.json, sends nothing).
Keep the repo PRIVATE.

## Access control (admin-approved, time-limited)
* Only the owner (`OWNER_CHAT_ID` secret) is always allowed. Anyone else who messages the bot gets "request sent";
  the owner receives a notification with buttons: 1 / 3 / 7 / 14 / 30 / 90 days, Custom days, Deny, Block.
* Access ends automatically on the chosen day (checked every 30 min); user and owner get a 24h reminder and an expiry notice.
* Owner commands: `/admin` (list + Grant/extend/Revoke buttons), `/grant <chat_id> <days>`, `/revoke <chat_id>`, `/block <chat_id>`.
* Security: webhook + API secrets compared in constant time, admin actions verified server-side (a user cannot approve
  themselves), blocked users are ignored silently, pending-request cap, re-request cooldown (24h), duplicate-update
  protection, parameterised SQL only, all user text HTML-escaped, least-privilege workflow token.
* Tests: `node worker/test/access.test.mjs` (in-memory, no network).
Upgrading an old database: `npx wrangler d1 execute jobbot --remote --file=worker/migration_access.sql`.
