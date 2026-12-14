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
* Access ends automatically on the chosen day (checked every 15 min); user and owner get a 24h reminder and an expiry notice.
* Owner commands: `/admin` (list + Grant/extend/Revoke buttons), `/grant <chat_id> <days>`, `/revoke <chat_id>`, `/block <chat_id>`.
* Security: webhook + API secrets compared in constant time, admin actions verified server-side (a user cannot approve
  themselves), blocked users are ignored silently, pending-request cap, re-request cooldown (24h), duplicate-update
  protection, parameterised SQL only, all user text HTML-escaped, least-privilege workflow token.
* Tests: `node worker/test/access.test.mjs` (in-memory, no network).
Upgrading an old database: `npx wrangler d1 execute jobbot --remote --file=worker/migration_access.sql`.

## Dynamic data (nothing is hardcoded in the code)
* **rules.json** - every matching word list: seniority/junior words, blocked non-dev roles, tech vocabulary, location groups
  (country -> cities), skill aliases and country codes for each job source. Edit it and the next run uses it; add a country by
  adding one entry to `location_groups` + `country_codes`.
* **Settings** - every tunable number (alerts per run, posting age window, query caps, experience tolerance, seniority thresholds), the currency maps and the
  immediate-joiner / client / consultancy phrase patterns are in `rules.json` (`settings`, `*_pattern`). `bot.py` holds no data lists.
* **Skills** - any skill a user types gets spelling variants generated automatically (spring boot -> springboot, node.js -> nodejs ...).
  Every user's skills also join the vocabulary used to spot "a different stack" in a title (a Rust user makes "Rust Engineer" a
  different stack for a Java user).
* **Talent500** - India GCC/MNC jobs from Talent500's own search API, searched by each user's skills. The list only has title/company/city, so each new job's
  full posting (description, skills, experience range, open date) is fetched once and cached in `state/` (limits in `rules.json` -> `settings.talent500_*`).
* **Searches** - Workable / Adzuna / JSearch queries, countries and cities are built from each user's own skills and locations,
  spread fairly across users. Remote-only users search globally. SmartRecruiters uses each user's country too.
* **Companies** - `companies.json` is only the starting list. Each run the bot (1) reads Greenhouse/Lever/Ashby links found in
  aggregator postings and (2) probes the company names it sees there for a Greenhouse/Lever/Ashby board. New boards are saved in
  `state/discovered.json` (kept between runs by the Actions cache) and fetched from then on. Names are re-probed after 30 days.
* **Alerts** - each message shows a match %, work mode (remote/hybrid/on-site), salary when the posting states one, and
  "Also asks" skills the job wants that are not in the profile.
* **Logs** - every run prints, per user, how many jobs were rejected and why (location, seniority, weak-skill-match, other-stack ...).
* Tests: `python test_match.py`
