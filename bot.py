"""Job fetcher/matcher. Runs in the cloud every 30 minutes (GitHub Actions).

Reads users (skills, experience, locations) from the Cloudflare Worker, fetches LIVE openings from company
career feeds (Greenhouse / Lever / Ashby - these only list roles that are open right now), matches each user
on whole-word skills + experience + location, and sends each NEW job to Telegram with an Apply button.

  python bot.py                 normal run
  python bot.py --dry           use sample users from sample_users.json, print only (no send, no API calls)

Env: TELEGRAM_BOT_TOKEN, WORKER_URL, API_SECRET
"""
import concurrent.futures as cf, hashlib, html, json, os, re, sys, time
import urllib.parse as up, urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # emoji-safe on Windows consoles
BASE = Path(__file__).parent
DRY = "--dry" in sys.argv
TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
WORKER = os.environ.get("WORKER_URL", "").rstrip("/")
API_SECRET = os.environ.get("API_SECRET", "")
ADZUNA_ID = os.environ.get("ADZUNA_APP_ID", "")          # optional: Adzuna India is skipped when these are unset
ADZUNA_KEY = os.environ.get("ADZUNA_APP_KEY", "")
ADZUNA_EVERY_MIN = int(os.environ.get("ADZUNA_EVERY_MIN", "120"))   # free tier is quota-limited; the job runs every 5 min
ADZUNA_MAX_QUERIES = 10
JSEARCH_KEY = os.environ.get("JSEARCH_API_KEY", "")      # optional (RapidAPI): Google-for-Jobs data incl. LinkedIn/Indeed/Naukri listings
JSEARCH_EVERY_MIN = int(os.environ.get("JSEARCH_EVERY_MIN", "720"))   # free tier is ~200 requests/month
JSEARCH_MAX_QUERIES = 3
WORKABLE_MAX_QUERIES = 8      # skills searched per run on Workable (no key, no quota)
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0 Safari/537.36"}
MAX_PER_RUN = 10          # messages per user per run
WINDOW_DAYS = 7           # only roles posted within this many days (already-sent jobs are never repeated)

SENIOR_HARD = re.compile(r"\b(staff|lead|principal|architect|manager|head|director|vp|distinguished)\b", re.I)
SENIOR_SOFT = re.compile(r"\b(senior|sr\.?)\b", re.I)    # allowed for profiles with 4+ years
JUNIOR = re.compile(r"\b(intern|internship|trainee|fresher|junior|jr\.?|graduate|new grad|apprentice)\b", re.I)
TECHY = re.compile(r"(engineer|developer|programmer|\bsde\b|devops|\bsre\b|architect|\bdata\b|scientist|\bqa\b|sdet|tester|\bml\b|\bai\b|full[\s-]?stack|backend|front[\s-]?end|software|platform|cloud)", re.I)
GENERIC = re.compile(r"(software (engineer|developer)|\bsde\b|programmer|backend|back-end|full[\s-]?stack)", re.I)
INDIA = re.compile(r"\b(india|bengaluru|bangalore|hyderabad|pune|chennai|mumbai|delhi|gurgaon|gurugram|noida|kolkata|ahmedabad|kochi|jaipur|indore|coimbatore|thiruvananthapuram|chandigarh)\b", re.I)
LOC_ALIAS = {"delhi ncr": ["delhi", "gurgaon", "gurugram", "noida", "faridabad", "ghaziabad"],
             "bangalore": ["bangalore", "bengaluru"], "bengaluru": ["bangalore", "bengaluru"],
             "kochi": ["kochi", "cochin"]}
# skill -> alternative spellings (whole-word matched, so "java" never matches "javascript")
SKILL_ALIAS = {
    "spring boot": ["spring boot", "springboot", "spring framework"], "microservices": ["microservice", "microservices", "micro-services"],
    "postgresql": ["postgresql", "postgres"], "postgres": ["postgresql", "postgres"], "kubernetes": ["kubernetes", "k8s"],
    "node": ["node.js", "nodejs", "node js"], "react": ["react", "reactjs", "react.js"], "angular": ["angular", "angularjs"],
    "genai": ["genai", "generative ai", "llm", "llms", "large language model"], "ai": ["artificial intelligence", "genai", "machine learning"],
    "machine learning": ["machine learning", "ml engineer", "deep learning"], "ci/cd": ["ci/cd", "ci-cd", "cicd", "jenkins", "github actions", "gitlab ci"],
    "dotnet": [".net", "dotnet", "asp.net", "c#"], "golang": ["golang"], "aws": ["aws", "amazon web services"], "gcp": ["gcp", "google cloud"],
    "hibernate": ["hibernate", "jpa"], "rest api": ["rest api", "restful", "rest apis"], "automation": ["automation", "sdet", "selenium"],
    "data engineer": ["data engineer", "data engineering", "etl"], "javascript": ["javascript", "ecmascript"], "ios": ["ios", "swift"],
}


# Admin-only categories: shown with a tag to the owner, hidden from everyone else.
IMMEDIATE = re.compile(r"(immediate(ly)?[\s-]*(joiner|joiners|joining|join|start|availability)|join(ing)?\s+immediately|urgent(ly)?\s*(hiring|requirement|opening|need)|"
                       r"\b(0|15)\s*(-|to)?\s*(15|30)?\s*days?\s*(notice|joiner)|notice period[^.]{0,25}(immediate|15 days|serving)|walk[\s-]?in)", re.I)
CLIENT = re.compile(r"(our client|client of|on behalf of|for (a|an|one of our)\s+(leading\s+|reputed\s+|top\s+)?(\w+\s+)?client|"
                    r"\b(c2h|contract[\s-]to[\s-]hire|third[\s-]party payroll|permanent placement|payroll)\b|(staffing|recruitment|placement) (firm|agency|partner))", re.I)
CONSULT_CO = re.compile(r"(consult|staffing|recruit|manpower|placement|talent|hr services|human resource|resourcing)", re.I)


def admin_tags(j):
    tags = []
    if IMMEDIATE.search(j["title"] + " " + j["desc"]):
        tags.append("⚡ Immediate joiner")
    if CLIENT.search(j["desc"]) or CONSULT_CO.search(j["company"]):
        tags.append("🏢 Client / consultancy opening")
    return tags


def skill_re(skill):
    alts = SKILL_ALIAS.get(skill, [skill])
    return re.compile(r"(?<![a-z0-9+#])(" + "|".join(re.escape(a) for a in alts) + r")(?![a-z0-9+#])", re.I)


def get(url, timeout=25):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def tg_send(chat, text, url=None):
    if DRY:
        print(f"[dry -> {chat}] {text.splitlines()[0][:90]}")
        return True
    body = {"chat_id": chat, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
    if url:
        body["reply_markup"] = {"inline_keyboard": [[{"text": "🔗 Apply / View job", "url": url}]]}
    req = urllib.request.Request(f"https://api.telegram.org/bot{TOKEN}/sendMessage", data=json.dumps(body).encode(),
                                 headers={"content-type": "application/json"})
    for attempt in range(4):                       # transient network errors must not crash the run
        try:
            urllib.request.urlopen(req, timeout=20).read()
            return True
        except urllib.error.HTTPError as e:
            if e.code in (400, 403):
                return False                       # bad message or user blocked the bot
            wait = 5 if e.code == 429 else 2 ** attempt
            if e.code == 429:
                try:
                    wait = min(int(json.loads(e.read()).get("parameters", {}).get("retry_after", 5)), 30)
                except Exception:
                    pass
            if e.code != 429 and e.code < 500:
                print(f"telegram HTTP {e.code}", file=sys.stderr)
                return None
            time.sleep(wait)
        except (urllib.error.URLError, OSError) as e:
            print(f"telegram network error ({type(e).__name__}), retry {attempt + 1}", file=sys.stderr)
            time.sleep(2 ** attempt)
    return None                                     # still failing: caller stops this user and saves progress


def api(path, body=None):
    for attempt in range(4):
        req = urllib.request.Request(WORKER + path, headers={"authorization": f"Bearer {API_SECRET}", "content-type": "application/json",
                                                              "user-agent": UA["User-Agent"]},
                                     data=json.dumps(body).encode() if body is not None else None)
        try:
            return json.loads(urllib.request.urlopen(req, timeout=30).read())
        except (urllib.error.URLError, OSError):
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)


def jid(job_id):
    return hashlib.sha1(job_id.encode()).hexdigest()[:8]


# ---------------- sources (live openings only) ----------------
def clean(t):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(html.unescape(t or "")))).strip()


def parse_dt(v):
    if not v:
        return None
    try:
        if isinstance(v, (int, float)):
            return datetime.fromtimestamp(v / 1000, timezone.utc)
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).astimezone(timezone.utc)
    except Exception:
        return None


def fetch_gh(slug):
    for j in json.loads(get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true")).get("jobs", []):
        yield dict(id=f"gh:{slug}:{j['id']}", company=slug, title=j["title"], url=j["absolute_url"],
                   loc=(j.get("location") or {}).get("name", ""), date=parse_dt(j.get("first_published") or j.get("updated_at")),
                   desc=clean(j.get("content")))


def fetch_lv(slug):
    for j in json.loads(get(f"https://api.lever.co/v0/postings/{slug}?mode=json")):
        c = j.get("categories") or {}
        yield dict(id=f"lv:{slug}:{j['id']}", company=slug, title=j["text"], url=j["hostedUrl"],
                   loc=" / ".join(filter(None, [c.get("location")] + (c.get("allLocations") or []))),
                   date=parse_dt(j.get("createdAt")), desc=j.get("descriptionPlain", ""))


def fetch_ab(slug):
    for j in json.loads(get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}")).get("jobs", []):
        if j.get("isListed") is False:
            continue
        yield dict(id=f"ab:{slug}:{j['id']}", company=slug, title=j["title"], url=j["jobUrl"],
                   loc=j.get("location", "") + (" Remote" if j.get("isRemote") else ""),
                   date=parse_dt(j.get("publishedAt")), desc=j.get("descriptionPlain", ""))


def fetch_sr(slug):
    """SmartRecruiters: India postings released within the window; full text is fetched only for those (accurate skill/years match)."""
    since = (datetime.now(timezone.utc) - timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    for off in (0, 100, 200):
        page = json.loads(get(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100&offset={off}&country=in&releasedAfter={since}"))
        for p in page.get("content", []):
            try:
                d = json.loads(get(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings/{p['id']}"))
            except Exception:
                continue
            if d.get("active") is False:
                continue
            secs = (d.get("jobAd") or {}).get("sections") or {}
            text = " ".join(clean((secs.get(k) or {}).get("text")) for k in ("jobDescription", "qualifications"))
            yield dict(id=f"sr:{slug}:{p['id']}", company=(p.get("company") or {}).get("name") or slug, title=p["name"],
                       url=d.get("postingUrl") or d.get("applyUrl", ""), loc=(p.get("location") or {}).get("fullLocation", "India"),
                       date=parse_dt(p.get("releasedDate")), desc=text)
        if len(page.get("content", [])) < 100:
            break


def fetch_workable(skills):
    """Workable's public job board search: thousands of small/mid companies, India only, full descriptions, no key needed."""
    for sk in skills[:WORKABLE_MAX_QUERIES]:
        token = ""
        for _ in range(3):                                   # up to 3 pages (~60 newest jobs) per skill
            qs = up.urlencode({"query": sk, "location": "India", "day_range": WINDOW_DAYS, **({"pageToken": token} if token else {})})
            try:
                data = json.loads(get(f"https://jobs.workable.com/api/v1/jobs?{qs}"))
            except Exception as e:
                print(f"workable failed for '{sk}': {type(e).__name__}", file=sys.stderr)
                break
            for j in data.get("jobs", []):
                if j.get("state") not in (None, "published"):
                    continue
                locs = j.get("locations") or []
                loc = ", ".join(locs) if locs else ", ".join(x for x in ((j.get("location") or {}).get("city"), (j.get("location") or {}).get("countryName")) if x)
                yield dict(id=f"wk:{j['id']}", company=(j.get("company") or {}).get("title") or "Unknown", title=clean(j.get("title")),
                           url=j.get("url", ""), loc=loc or "India", date=parse_dt(j.get("created")),
                           desc=clean((j.get("description") or "") + " " + (j.get("requirementsSection") or "")))
            token = data.get("nextPageToken") or ""
            if not token or len(data.get("jobs", [])) < 10:
                break
            time.sleep(0.3)


def jsearch_due():
    return bool(JSEARCH_KEY) and (DRY or (int(time.time() // 60) % JSEARCH_EVERY_MIN) < 10)


def fetch_jsearch(skills):
    for sk in skills[:JSEARCH_MAX_QUERIES]:
        qs = up.urlencode({"query": f"{sk} developer in India", "page": 1, "num_pages": 1, "country": "in", "date_posted": "3days"})
        req = urllib.request.Request(f"https://jsearch.p.rapidapi.com/search?{qs}",
                                     headers={"X-RapidAPI-Key": JSEARCH_KEY, "X-RapidAPI-Host": "jsearch.p.rapidapi.com", **UA})
        try:
            data = json.loads(urllib.request.urlopen(req, timeout=30).read())
        except Exception as e:
            print(f"jsearch failed for '{sk}': {type(e).__name__}", file=sys.stderr)
            continue
        for j in data.get("data", []):
            ctry = "India" if (j.get("job_country") or "").upper() == "IN" else j.get("job_country")
            loc = ", ".join(x for x in (j.get("job_city"), j.get("job_state"), ctry) if x and x != "null")
            yield dict(id=f"js:{j['job_id']}", company=j.get("employer_name") or "Unknown", title=clean(j.get("job_title")),
                       url=j.get("job_apply_link", ""), loc=loc or ("Remote" if j.get("job_is_remote") else "India"),
                       date=parse_dt(j.get("job_posted_at_datetime_utc")), desc=f"{clean(j.get('job_description'))[:3000]} {sk}")
        time.sleep(0.5)


def adzuna_due():
    if not (ADZUNA_ID and ADZUNA_KEY):
        return False
    return DRY or (int(time.time() // 60) % ADZUNA_EVERY_MIN) < 10     # one 10-minute window per period (runs are every 5 min)


def fetch_adzuna(skills):
    """Adzuna India, newest first. Snippets are short, so the searched skill is appended to desc as a match hint."""
    for sk in skills[:ADZUNA_MAX_QUERIES]:
        qs = up.urlencode({"app_id": ADZUNA_ID, "app_key": ADZUNA_KEY, "results_per_page": 50, "what": sk,
                           "max_days_old": WINDOW_DAYS, "sort_by": "date", "content-type": "application/json"})
        try:
            data = json.loads(get(f"https://api.adzuna.com/v1/api/jobs/in/search/1?{qs}"))
        except Exception as e:
            print(f"adzuna failed for '{sk}': {type(e).__name__}", file=sys.stderr)    # never print the URL (contains the key)
            continue
        for j in data.get("results", []):
            area = (j.get("location") or {}).get("area") or []
            yield dict(id=f"az:{j['id']}", company=(j.get("company") or {}).get("display_name") or "Unknown",
                       title=clean(j.get("title")), url=j.get("redirect_url", ""),
                       loc=", ".join(area) or (j.get("location") or {}).get("display_name", ""),
                       date=parse_dt(j.get("created")), desc=f"{clean(j.get('description'))} {sk}")
        time.sleep(0.5)


def collect(users=()):
    comps = json.loads((BASE / "companies.json").read_text())
    tasks = [(fetch_gh, s) for s in comps.get("gh", [])] + [(fetch_lv, s) for s in comps.get("lv", [])] + \
            [(fetch_ab, s) for s in comps.get("ab", [])] + \
            [(fetch_sr, s) for s in comps.get("sr", [])]

    def run(t):
        try:
            return list(t[0](t[1]))
        except Exception as e:
            print(f"source failed {t[0].__name__}:{t[1]}: {str(e)[:60]}", file=sys.stderr)
            return []
    out = {}
    with cf.ThreadPoolExecutor(10) as ex:
        for lst in ex.map(run, tasks):
            for j in lst:
                out.setdefault(j["id"], j)
    if adzuna_due():
        skills = list(dict.fromkeys(s for u in users for s in u["skills"]))
        n0 = len(out)
        for j in fetch_adzuna(skills):
            out.setdefault(j["id"], j)
        print(f"adzuna: +{len(out) - n0} postings from {min(len(skills), ADZUNA_MAX_QUERIES)} skill searches")
    skills_all = list(dict.fromkeys(s for u in users for s in u["skills"]))
    if skills_all:
        n0 = len(out)
        for j in fetch_workable(skills_all):
            if j["date"]:
                out.setdefault(j["id"], j)
        print(f"workable: +{len(out) - n0} small/mid-company postings from {min(len(skills_all), WORKABLE_MAX_QUERIES)} skill searches")
    if jsearch_due():
        skills = list(dict.fromkeys(s for u in users for s in u["skills"]))
        n0 = len(out)
        for j in fetch_jsearch(skills):
            if j["date"]:
                out.setdefault(j["id"], j)
        print(f"jsearch: +{len(out) - n0} postings from {min(len(skills), JSEARCH_MAX_QUERIES)} skill searches")
    return list(out.values())


# ---------------- matching ----------------
def loc_match(jloc, wanted):
    jl = (jloc or "").lower().strip()
    for w in wanted:
        if w == "india" and INDIA.search(jl):
            return True
        if w == "remote" and (re.search(r"\b(worldwide|anywhere|apac|asia|global)\b", jl) or
                              re.fullmatch(r"(fully |100% )?remote( ?\(?(any ?where|global)\)?)?", jl) or
                              (INDIA.search(jl) and "remote" in jl)):
            return True
        if w in ("anywhere", "worldwide", "global", "any"):
            return True
        if w not in ("india", "remote") and any(a in jl for a in LOC_ALIAS.get(w, [w])):
            return True
    return False


def years_fit(text, lo_u, hi_u):
    rng = []
    for m in re.finditer(r"(\d{1,2})\s*(\+)?\s*(?:(?:-|–|to)\s*(\d{1,2}))?\s*\+?\s*(?:years|yrs|year)", text, re.I):
        lo = int(m.group(1))
        if lo > 20:
            continue
        hi = int(m.group(3)) if m.group(3) else (lo + 10 if m.group(2) or "+" in m.group(0) else lo)
        rng.append((lo, hi))
    if not rng:
        return "not stated"
    if max(lo for lo, _ in rng) > hi_u + 2:      # tolerate asks up to 2 yrs above your range
        return None
    return f"{lo_u}-{hi_u} yrs fit" if any(lo <= hi_u + 2 and hi >= lo_u - 1 for lo, hi in rng) else None


def match(job, u, regs):
    lo, hi = u["exp"]
    if hi <= 7 and SENIOR_HARD.search(job["title"]):
        return None
    if hi <= 3 and SENIOR_SOFT.search(job["title"]):
        return None
    if lo >= 1 and JUNIOR.search(job["title"]):
        return None
    if not loc_match(job["loc"], u["locs"]):
        return None
    t_hits = [s for s, r in regs.items() if r.search(job["title"])]
    d_hits = [s for s, r in regs.items() if r.search(job["desc"])]
    primary = list(regs)[:2]                       # the skills the user listed first = their core stack
    core = any(p in d_hits for p in primary)
    if not (t_hits or (len(d_hits) >= 2 and core and TECHY.search(job["title"])) or (GENERIC.search(job["title"]) and core)):
        return None
    fit = years_fit(job["desc"] + " " + job["title"], lo, hi)
    if fit is None:
        return None
    hits = list(dict.fromkeys(t_hits + d_hits))
    return fit, hits, len(t_hits) * 3 + len(d_hits)


def ago(d):
    m = max(int((datetime.now(timezone.utc) - d).total_seconds() / 60), 0)
    return f"{m}m ago" if m < 60 else f"{m // 60}h ago" if m < 48 * 60 else f"{m // 1440}d ago"


def fmt(j, fit, hits, tags=()):
    nl = chr(10)
    hot = "🔥 NEW · " if (datetime.now(timezone.utc) - j["date"]) < timedelta(hours=3) else ""
    tag = (" · ".join(tags) + nl) if tags else ""
    return (f'{tag}{hot}<b>{html.escape(j["title"])}</b>{nl}🏢 {html.escape(j["company"].replace("-", " ").title())}{nl}'
            f'📍 {html.escape(j["loc"] or "see posting")}{nl}🧰 Matches: {html.escape(", ".join(hits[:6]))}{nl}'
            f'⏱ Experience: {fit} | Posted {ago(j["date"])}')


def main():
    if DRY:
        users = json.loads((BASE / "sample_users.json").read_text())
    elif not (WORKER and API_SECRET and TOKEN):
        print("WORKER_URL / API_SECRET / TELEGRAM_BOT_TOKEN not set yet - nothing to do"); return
    else:
        users = api("/api/users")
    if not users:
        print("no active users"); return
    jobs = collect(users)
    now = datetime.now(timezone.utc)
    fresh = [j for j in jobs if j["date"] and now - j["date"] <= timedelta(days=WINDOW_DAYS)]
    print(f"fetched {len(jobs)} live postings, {len(fresh)} posted in last {WINDOW_DAYS} days, {len(users)} active users")
    for u in users:
        regs = {s: skill_re(s) for s in u["skills"]}
        sent = set(u["sent"])
        todo = []
        for j in fresh:
            if jid(j["id"]) in sent:
                continue
            m = match(j, u, regs)
            if not m:
                continue
            tags = admin_tags(j)
            if tags and not u.get("owner"):
                continue                      # consultancy / client / immediate-joiner posts are admin-only
            todo.append((m[2] + (100 if tags else 0), j["date"], j, m[0], m[1], tags))
        grouped, dup_ids = {}, {}
        for item in todo:                              # one alert per company+title (boards list the same role once per city)
            k = (item[2]["company"].lower().strip(), item[2]["title"].lower().strip())
            if k in grouped:
                dup_ids[k].append(jid(item[2]["id"]))
            else:
                grouped[k] = item; dup_ids[k] = []
        todo = list(grouped.values())
        extra = {jid(it[2]["id"]): dup_ids[k] for k, it in grouped.items()}      # variants to mark as sent too
        todo.sort(key=lambda x: (x[1], x[0]), reverse=True)     # newest first (be early to apply), then best skill match
        if not todo:
            continue
        add = []
        if len(todo) > MAX_PER_RUN:
            tg_send(u["chat"], f"<b>{len(todo)} new jobs match your profile</b> - sending the {MAX_PER_RUN} best now, the rest in the next run.")
        ublocked = []
        for _, _, j, fit, hits, tags in todo[:MAX_PER_RUN]:
            ok = tg_send(u["chat"], fmt(j, fit, hits, tags), j["url"])
            if ok is False:
                ublocked.append(u["chat"]); break
            if ok is None:
                break                              # temporary Telegram problem: keep what was sent, retry the rest next run
            add.append(jid(j["id"])); add.extend(extra.get(jid(j["id"]), [])); time.sleep(1.1)
        print(f"  user ...{str(u['chat'])[-2:]}: {len(todo)} matches, sent {len(add)}")
        if not DRY and (add or ublocked):          # save after every user so a later failure never causes repeats
            try:
                api("/api/sent", {"updates": [{"chat": u["chat"], "add": add}] if add else [], "blocked": ublocked})
            except Exception as e:
                print(f"could not save sent state for user ...{str(u['chat'])[-2:]}: {type(e).__name__}", file=sys.stderr)


if __name__ == "__main__":
    main()
