"""Job fetcher/matcher. Runs in the cloud every 30 minutes (GitHub Actions).

Reads users (skills, experience, locations) from the Cloudflare Worker, fetches LIVE openings from company
career feeds (Greenhouse / Lever / Ashby - these only list roles that are open right now), matches each user
on whole-word skills + experience + location, and sends each NEW job to Telegram with an Apply button.

  python bot.py                 normal run
  python bot.py --dry           use sample users from sample_users.json, print only (no send, no API calls)

Env: TELEGRAM_BOT_TOKEN, WORKER_URL, API_SECRET
"""
import concurrent.futures as cf, hashlib, html, json, os, re, sys, time
import urllib.error, urllib.parse as up, urllib.request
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
JSEARCH_KEY = os.environ.get("JSEARCH_API_KEY", "")      # optional (RapidAPI): Google-for-Jobs data incl. LinkedIn/Indeed/Naukri listings
JOOBLE_KEY = os.environ.get("JOOBLE_API_KEY", "")        # optional: free key from jooble.org/api/about (aggregates Naukri-style Indian boards)
JOOBLE_EVERY_MIN = int(os.environ.get("JOOBLE_EVERY_MIN", "720"))   # free keys have small request quotas -> few calls, spread out
WORKDAY_EVERY_MIN = int(os.environ.get("WORKDAY_EVERY_MIN", "60"))   # Workday refuses portals that are asked too often
JSEARCH_EVERY_MIN = int(os.environ.get("JSEARCH_EVERY_MIN", "720"))   # free tier is ~200 requests/month
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0 Safari/537.36"}

# ---------------- rules: every word list lives in rules.json (edit it, no code change needed) ----------------
RULES = json.loads((BASE / "rules.json").read_text(encoding="utf-8"))
CFG = RULES["settings"]                          # every tunable number lives in rules.json -> "settings"
ADZUNA_MAX_QUERIES, JSEARCH_MAX_QUERIES, WORKABLE_MAX_QUERIES = CFG["adzuna_max_queries"], CFG["jsearch_max_queries"], CFG["workable_max_queries"]
MAX_PER_RUN, WINDOW_DAYS = CFG["max_per_run"], CFG["window_days"]
DISCOVER_MAX, DISCOVER_RETRY_DAYS = CFG["discover_max"], CFG["discover_retry_days"]


def _term(t):                      # 'recruit*' -> prefix match
    return re.escape(t.rstrip("*")) + (r"\w*" if t.endswith("*") else "")


def words_rx(terms):
    """Whole-word alternation of terms ('java' never matches 'javascript')."""
    ts = sorted({_term(t) for t in terms if t}, key=len, reverse=True)
    return re.compile(r"(?<![a-z0-9+#])(" + "|".join(ts) + r")(?![a-z0-9+#])", re.I) if ts else re.compile(r"(?!x)x")


def substr_rx(terms):
    """Substring match for title words ('engineer' also hits 'engineering'); very short words stay whole-word."""
    ts = sorted({re.escape(t) if len(t) > 3 else r"(?<![a-z0-9])" + re.escape(t) + r"(?![a-z0-9])" for t in terms if t}, key=len, reverse=True)
    return re.compile("|".join(ts), re.I) if ts else re.compile(r"(?!x)x")


SENIOR_HARD = words_rx(RULES["seniority_hard"])
SENIOR_LEAD = words_rx(RULES.get("seniority_lead", []))   # blocked only for profiles under 4 years
SENIOR_SOFT = words_rx(RULES["seniority_soft"])          # allowed for profiles with 4+ years
JUNIOR = words_rx(RULES["junior"])
TECHY = substr_rx(RULES["dev_title_words"])
GENERIC = substr_rx(RULES["generic_dev_titles"])
_HL = "|".join(sorted(map(re.escape, RULES["high_level_titles"]), key=len, reverse=True))
LEVEL_HIGH = re.compile(rf"\b(engineer|developer|sde|swe|programmer)\s*[-–]?\s*({_HL})\b|\b(sde|swe)[\s-]*({_HL})\b|\bl[5-9]\b", re.I)
LOC_GROUPS = {g: words_rx(c) for g, c in RULES["location_groups"].items()}
CITY_GROUP = {c: g for g, cs in RULES["location_groups"].items() for c in cs}      # 'pune' -> 'india'
LOC_ALIAS = RULES["location_alias"]
REMOTE_ANY = words_rx(RULES["remote_markers"])
COUNTRY_CODES = RULES["country_codes"]
ROLE_BLOCK = [(words_rx(r["title"]), (re.compile("|".join(map(re.escape, r["unless_skill"])), re.I) if r.get("unless_skill") else None))
              for r in RULES["role_blocks"]]


def skill_variants(skill):
    """Any skill a user types gets its spelling variants generated automatically (spring boot -> springboot, spring-boot;
    node.js -> nodejs, node js; microservice <-> microservices), plus the aliases listed in rules.json."""
    s = skill.lower().strip()
    out = {s}
    if not s.startswith("."):
        base = re.sub(r"[.\-_/]+", " ", s).strip()
        out |= {base, base.replace(" ", ""), base.replace(" ", "-"), base.replace(" ", ".")}
        if s.endswith(".js"):
            out |= {s[:-3], s[:-3] + "js", s[:-3] + " js"}
    out.add(s[:-1] if s.endswith("s") and len(s) > 4 else s + "s")
    out |= {a.lower() for a in RULES["skill_alias"].get(s, [])}
    return {v for v in out if v}


def skill_key(skill):
    return re.sub(r"(?<=.{4})s$", "", re.sub(r"[^a-z0-9+#]", "", skill.lower()))


def skill_re(skill):
    return words_rx(skill_variants(skill))


def set_vocab(users=()):
    """Tech vocabulary used to spot 'a different stack' in a title = rules.json tech_terms + every user's own skills."""
    global TECH_RX, VOCAB
    VOCAB = list(dict.fromkeys([t.lower() for t in RULES["tech_terms"]] + [s.lower() for u in users for s in u.get("skills", [])]))
    TECH_RX = words_rx(VOCAB)


set_vocab()


# Admin-only categories: shown with a tag to the owner, hidden from everyone else.
IMMEDIATE = re.compile(RULES["immediate_pattern"], re.I)
CLIENT = re.compile(RULES["client_pattern"], re.I)
CONSULT_CO = re.compile(RULES["consultancy_pattern"], re.I)


def admin_tags(j):
    tags = []
    if IMMEDIATE.search(j["title"] + " " + j["desc"]):
        tags.append("⚡ Immediate joiner")
    if CLIENT.search(j["desc"]) or CONSULT_CO.search(j["company"]):
        tags.append("🏢 Client / consultancy opening")
    return tags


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


def ckey(j):
    """Same role, different source (Greenhouse vs Workable vs Adzuna) -> same key, so it is never sent twice."""
    norm = lambda x: re.sub(r"[^a-z0-9]", "", x.lower())
    return jid(f"k:{norm(j['company'])}|{norm(j['title'])}")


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
                   desc=clean(j.get("content")), salary=_gh_salary(j))


def fetch_lv(slug):
    for j in json.loads(get(f"https://api.lever.co/v0/postings/{slug}?mode=json")):
        c = j.get("categories") or {}
        yield dict(id=f"lv:{slug}:{j['id']}", company=slug, title=j["text"], url=j["hostedUrl"],
                   loc=" / ".join(filter(None, [c.get("location")] + (c.get("allLocations") or []))),
                   date=parse_dt(j.get("createdAt")), desc=j.get("descriptionPlain", ""), salary=_lv_salary(j),
                   mode=(j.get("workplaceType") or "").lower())


def fetch_ab(slug):
    for j in json.loads(get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true")).get("jobs", []):
        if j.get("isListed") is False:
            continue
        yield dict(id=f"ab:{slug}:{j['id']}", company=slug, title=j["title"], url=j["jobUrl"],
                   loc=j.get("location", "") + (" Remote" if j.get("isRemote") else ""),
                   date=parse_dt(j.get("publishedAt")), desc=j.get("descriptionPlain", ""),
                   salary=str((j.get("compensation") or {}).get("compensationTierSummary") or ""), mode=(j.get("workplaceType") or "").lower())


def fetch_sr(slug, code="in"):
    """SmartRecruiters: postings in one country released within the window; full text is fetched only for those (accurate match)."""
    since = (datetime.now(timezone.utc) - timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    for off in (0, 100, 200):
        page = json.loads(get(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100&offset={off}&country={code}&releasedAfter={since}"))
        for p in page.get("content", []):
            try:
                d = json.loads(get(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings/{p['id']}"))
            except Exception:
                continue
            if d.get("active") is False:
                continue
            secs = (d.get("jobAd") or {}).get("sections") or {}
            text = " ".join(clean((secs.get(k) or {}).get("text")) for k in ("jobDescription", "qualifications"))
            loc = p.get("location") or {}
            yield dict(id=f"sr:{slug}:{p['id']}", company=(p.get("company") or {}).get("name") or slug, title=p["name"],
                       url=d.get("postingUrl") or d.get("applyUrl", ""), loc=loc.get("fullLocation") or loc.get("country", ""),
                       date=parse_dt(p.get("releasedDate")), desc=text, mode="remote" if loc.get("remote") else "")
        if len(page.get("content", [])) < 100:
            break


def _retry_429(req):
    """Workday refuses bursts with HTTP 429: wait and try again."""
    for attempt in (1, 2, 3, 4):
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            if e.code != 429 or attempt == 4:
                raise
            time.sleep(3 * attempt)


def fetch_wd(spec, countries=("India",)):
    """Workday careers page (spec = tenant|instance|site). Details are read only for developer roles posted recently."""
    tenant, instance, site = spec.split("|")
    host = f"https://{tenant}.wd{instance}.myworkdayjobs.com"
    api = f"{host}/wday/cxs/{tenant}/{site}"
    found = {}
    # one page for at most three countries, India first: Workday refuses a portal asked more often than that
    for country in sorted(countries, key=lambda c: c != "India")[:3]:
        body = json.dumps({"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": f"software engineer {country}"}).encode()
        try:
            page = _retry_429(urllib.request.Request(f"{api}/jobs", data=body,
                                                     headers={**UA, "Content-Type": "application/json"}))
        except urllib.error.HTTPError as e:
            if e.code != 429 or not found:
                raise
            break                                   # keep what the earlier countries returned
        for p in page.get("jobPostings", []):
            found.setdefault(p.get("externalPath", ""), p)
    budget = 20
    deadline = time.time() + 45          # the whole run has a time limit; newest postings come first anyway
    for path, p in found.items():
        if time.time() > deadline:
            break
        age = re.search(r"(today|yesterday|(\d+)\+? days)", p.get("postedOn", ""), re.I)
        if not path or not budget or not TECHY.search(p.get("title", "").lower()) or (age and int(age.group(2) or 0) > WINDOW_DAYS):
            continue
        budget -= 1
        time.sleep(0.3)
        try:
            d = _retry_429(urllib.request.Request(api + path, headers={**UA, "Accept": "application/json"}))["jobPostingInfo"]
        except Exception:
            continue
        loc = " / ".join([d.get("location", "")] + (d.get("additionalLocations") or []))
        country = (d.get("country") or {}).get("descriptor", "")
        yield dict(id=f"wd:{tenant}:{d.get('jobReqId') or path}", company=tenant, title=p["title"],
                   url=d.get("externalUrl") or f"{host}/{site}{path}", loc=f"{loc}, {country}",
                   date=parse_dt(d.get("startDate")), desc=clean(d.get("jobDescription")))


AMAZON_CODES = {"India": "IND", "United Kingdom": "GBR", "United States": "USA", "Germany": "DEU", "Canada": "CAN",
                "Singapore": "SGP", "United Arab Emirates": "ARE", "Australia": "AUS", "Netherlands": "NLD", "Ireland": "IRL"}


def fetch_amazon(_, countries=("India",)):
    for country in countries:
        code = AMAZON_CODES.get(country)
        if not code:
            continue
        q = up.urlencode({"base_query": "software engineer", "sort": "recent", "result_limit": 100,
                          "normalized_country_code[]": code})
        for j in json.loads(get(f"https://www.amazon.jobs/en/search.json?{q}")).get("jobs", []):
            try:
                date = datetime.strptime(" ".join(j["posted_date"].split()), "%B %d, %Y").replace(tzinfo=timezone.utc)
            except (KeyError, ValueError):
                continue
            yield dict(id=f"amz:{j.get('id_icims') or j.get('job_path')}", company="Amazon", title=j.get("title", ""),
                       url="https://www.amazon.jobs" + j.get("job_path", ""), loc=j.get("normalized_location") or j.get("location", ""),
                       date=date, desc=clean(j.get("description", "") + " " + j.get("basic_qualifications", "")))


def user_countries(users):
    """Country names (for portal searches) behind the users' chosen locations; India when nobody chose one."""
    names = []
    for u in users:
        for w in u.get("locs", []):
            group = w if w in LOC_GROUPS else CITY_GROUP.get(w)
            if group and group not in names:
                names.append(group)
    full = {"uae": "United Arab Emirates", "united kingdom": "United Kingdom", "united states": "United States"}
    return [full.get(n, n.title()) for n in names] or ["India"]


# ---------------- salary / work-mode helpers ----------------
CUR = RULES["currency_symbols"]
ADZUNA_CUR = RULES["adzuna_currency"]
_SAL = re.compile(r"(?:₹|INR|Rs\.?|USD|\$|£|€|EUR|GBP)\s?\d[\d,.]*\s?(?:k|lpa|lakhs?|lacs?|cr|crores?|m)?"
                  r"(?:\s?(?:-|–|to)\s?(?:₹|INR|Rs\.?|USD|\$|£|€|EUR|GBP)?\s?\d[\d,.]*\s?(?:k|lpa|lakhs?|lacs?|cr|crores?|m)?)?(?:\s?(?:per|/)\s?(?:year|annum|yr|month|hour))?"
                  r"|\d[\d.]*\s?(?:-|–|to)\s?\d[\d.]*\s?lpa", re.I)


def money(lo, hi, cur="", per=""):
    try:
        lo, hi = float(lo or 0), float(hi or 0)
    except (TypeError, ValueError):
        return ""
    if not (lo or hi):
        return ""
    cur = (cur or "").upper()
    sym = CUR.get(cur, f"{cur} " if cur else "")
    f = lambda x: f"{x / 100000:g}L" if cur == "INR" and x >= 100000 else f"{x / 1000:g}k" if x >= 10000 else f"{x:g}"
    rng = f(lo or hi) if (not hi or not lo or lo == hi) else f"{f(lo)}-{f(hi)}"
    return f"{sym}{rng}" + (f"/{per}" if per else "")


def _gh_salary(j):
    r = (j.get("pay_input_ranges") or [{}])[0]
    return money((r.get("min_cents") or 0) / 100, (r.get("max_cents") or 0) / 100, r.get("currency_type", ""), "yr") if r else ""


def _lv_salary(j):
    r = j.get("salaryRange") or {}
    return money(r.get("min"), r.get("max"), r.get("currency", ""), "yr" if "year" in str(r.get("interval", "")) else "") if r else ""


def find_salary(text):
    m = _SAL.search(text or "")
    return m.group(0).strip() if m and len(m.group(0)) >= 4 else ""


def work_mode(j):
    head = f'{j["title"]} {j["loc"]} {j.get("mode", "")}'.lower()
    if "hybrid" in head:
        return "Hybrid"
    if "remote" in head or "telecommute" in head:
        return "Remote"
    if "on-site" in head or "onsite" in head or "on_site" in head:
        return "On-site"
    d = j["desc"][:1500].lower()
    if "hybrid" in d:
        return "Hybrid"
    if re.search(r"\b(fully remote|100% remote|work from home|remote[- ]first)\b", d):
        return "Remote"
    if re.search(r"\b(on-?site|work from office|wfo)\b", d):
        return "On-site"
    return ""


# ---------------- user-driven search plan (nothing fixed to one country or skill) ----------------
def role_query(skill):
    """Job boards rank role phrases ('java developer') far better than bare skills ('postgresql')."""
    return skill if re.search(r"engineer|developer|architect|scientist|analyst|\bsde\b|devops|\bsre\b", skill, re.I) else f"{skill} developer"


def user_places(u):
    """Where to search for a user: a country (cities map to theirs via rules.json), or the raw text they typed. Remote-only -> global."""
    out = []
    for w in u["locs"]:
        if w in ("remote", "anywhere", "worldwide", "global", "any"):
            continue
        g = w if w in COUNTRY_CODES else CITY_GROUP.get(w)
        out.append(("country", g) if g else ("raw", w))
    return list(dict.fromkeys(out))


def search_plan(users, limit, query=None):
    """(query, kind, place) triples spread fairly across users: every user's 1st skill, then 2nd skill, ... in each of their places."""
    out, depth = [], max((len(u["skills"]) for u in users), default=0)
    for i in range(depth):
        for u in users:
            if i < len(u["skills"]):
                q = (query or role_query)(u["skills"][i])
                for kind, place in (user_places(u) or [(None, None)]):
                    if (q, kind, place) not in out:
                        out.append((q, kind, place))
    return out[:limit]


def country_codes(users, source):
    """Country codes (for a given source) of every country any user searches in."""
    return list(dict.fromkeys(COUNTRY_CODES[p][source] for u in users for k, p in user_places(u)
                              if k == "country" and source in COUNTRY_CODES.get(p, {})))


def fetch_workable(plan):
    """Workable's public job board search: thousands of small/mid companies, full descriptions, no key needed."""
    for q, kind, place in plan:
        loc = COUNTRY_CODES.get(place, {}).get("workable") if kind == "country" else place if kind == "raw" else None
        token = ""
        for _ in range(3):                                   # up to 3 pages (~60 newest jobs) per search
            qs = up.urlencode({"query": q, **({"location": loc} if loc else {}), "day_range": WINDOW_DAYS, **({"pageToken": token} if token else {})})
            try:
                data = json.loads(get(f"https://jobs.workable.com/api/v1/jobs?{qs}"))
            except Exception as e:
                print(f"workable failed for '{q}': {type(e).__name__}", file=sys.stderr)
                break
            for j in data.get("jobs", []):
                if j.get("state") not in (None, "published"):
                    continue
                locs = j.get("locations") or []
                jl = ", ".join(locs) if locs else ", ".join(x for x in ((j.get("location") or {}).get("city"), (j.get("location") or {}).get("countryName")) if x)
                yield dict(id=f"wk:{j['id']}", company=(j.get("company") or {}).get("title") or "Unknown", title=clean(j.get("title")),
                           url=j.get("url", ""), loc=jl or (loc or ""), date=parse_dt(j.get("created")),
                           desc=clean((j.get("description") or "") + " " + (j.get("requirementsSection") or "")),
                           mode="remote" if j.get("workplace") == "remote" or j.get("remote") else (j.get("workplace") or ""))
            token = data.get("nextPageToken") or ""
            if not token or len(data.get("jobs", [])) < 10:
                break
            time.sleep(0.3)


# ---------------- free open job feeds + 'Who is hiring' posts (small companies, startups, anyone who posts a role) ----------------
def _sec(v):
    """epoch seconds (str/int) -> datetime"""
    try:
        return parse_dt(float(v) * 1000)
    except (TypeError, ValueError):
        return None


def _json(url):
    return json.loads(get(url))


def fetch_remotive():
    for j in _json("https://remotive.com/api/remote-jobs?category=software-dev").get("jobs", []):
        yield dict(id=f"rt:{j['id']}", company=j.get("company_name", "").strip() or "Unknown", title=clean(j.get("title")), url=j.get("url", ""),
                   loc=f'{j.get("candidate_required_location") or "Worldwide"} Remote', date=parse_dt(j.get("publication_date")),
                   desc=clean(j.get("description")), mode="remote", salary=j.get("salary") or "")


def fetch_remoteok():
    for j in _json("https://remoteok.com/api")[1:]:                       # first element is the legal notice
        yield dict(id=f"ro:{j['id']}", company=j.get("company") or "Unknown", title=clean(j.get("position")), url=j.get("url") or j.get("apply_url", ""),
                   loc=f'{j.get("location") or "Worldwide"} Remote', date=parse_dt(j.get("date")), desc=clean(j.get("description")), mode="remote")


def fetch_arbeitnow():
    for page in (1, 2, 3):
        for j in _json(f"https://www.arbeitnow.com/api/job-board-api?page={page}").get("data", []):
            yield dict(id=f"an:{j['slug']}", company=j.get("company_name") or "Unknown", title=clean(j.get("title")), url=j.get("url", ""),
                       loc=(j.get("location") or "") + (" Remote" if j.get("remote") else ""), date=_sec(j.get("created_at")),
                       desc=clean(j.get("description")), mode="remote" if j.get("remote") else "")


def fetch_himalayas():
    cursor = ""
    for _ in range(3):
        d = _json("https://himalayas.app/jobs/api?limit=100" + (f"&cursor={cursor}" if cursor else ""))
        for j in d.get("jobs", []):
            places = j.get("locationRestrictions") or []
            yield dict(id=f"hm:{j.get('guid') or j.get('applicationLink')}", company=j.get("companyName") or "Unknown", title=clean(j.get("title")),
                       url=j.get("applicationLink") or j.get("guid", ""), loc=(", ".join(places) if places else "Worldwide") + " Remote",
                       date=_sec(j.get("pubDate")), desc=clean(j.get("description")), mode="remote")
        cursor = d.get("nextCursor") or ""
        if not cursor:
            break


def fetch_jobicy():
    for j in _json("https://jobicy.com/api/v2/remote-jobs?count=100&industry=dev").get("jobs", []):
        yield dict(id=f"jc:{j['id']}", company=j.get("companyName") or "Unknown", title=clean(j.get("jobTitle")), url=j.get("url", ""),
                   loc=f'{j.get("jobGeo") or "Worldwide"} Remote', date=parse_dt(j.get("pubDate")), desc=clean(j.get("jobDescription")), mode="remote")


def fetch_jobicy_skills(users, limit=10):
    """Jobicy tag search for every user's own skills (round-robin, first skills first) - the generic feed misses niche stacks."""
    skills = []
    for i in range(max((len(u["skills"]) for u in users), default=0)):
        for u in users:
            if i < len(u["skills"]) and u["skills"][i] not in skills:
                skills.append(u["skills"][i])
    for sk in skills[:limit]:
        try:
            jobs = _json(f"https://jobicy.com/api/v2/remote-jobs?count=50&tag={up.quote(sk)}").get("jobs", [])
        except Exception as e:
            print(f"jobicy tag failed for '{sk}': {type(e).__name__}", file=sys.stderr)
            continue
        for j in jobs:
            yield dict(id=f"jc:{j['id']}", company=j.get("companyName") or "Unknown", title=clean(j.get("jobTitle")), url=j.get("url", ""),
                       loc=f'{j.get("jobGeo") or "Worldwide"} Remote', date=parse_dt(j.get("pubDate")), desc=clean(j.get("jobDescription")), mode="remote")
        time.sleep(0.4)


def hn_job(c):
    """One top-level comment of the monthly 'Ask HN: Who is hiring?' thread -> a job. Posters write 'Company | Role | Location | ...' on line 1."""
    text = html.unescape(c.get("comment_text") or "")
    head = clean(re.split(r"<p>|<br\s*/?>", text, maxsplit=1)[0])
    if len(head) < 8:
        return None
    parts = [x.strip() for x in head.split("|")]
    company = parts[0][:60] or "Unknown"
    title = parts[1] if len(parts) > 1 else head[:100]
    return dict(id=f"hn:{c['objectID']}", company=company, title=title[:120], url=f"https://news.ycombinator.com/item?id={c['objectID']}",
                loc=" | ".join(parts[2:])[:120] if len(parts) > 2 else head, date=parse_dt(c.get("created_at")), desc=clean(text))


def fetch_hn_hiring():
    """Latest 'Who is hiring?' thread: small companies and founders posting roles directly."""
    s = _json("https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&hitsPerPage=6")
    story = next((h for h in s.get("hits", []) if "who is hiring" in (h.get("title") or "").lower()), None)
    if not story:
        return
    for page in range(4):
        d = _json(f"https://hn.algolia.com/api/v1/search_by_date?tags=comment,story_{story['objectID']}&hitsPerPage=500&page={page}")
        for c in d.get("hits", []):
            if str(c.get("parent_id")) == str(story["objectID"]):         # top-level comments only = actual job posts
                j = hn_job(c)
                if j:
                    yield j
        if page + 1 >= d.get("nbPages", 0):
            break


OPEN_FEEDS = [("remotive", fetch_remotive), ("remoteok", fetch_remoteok), ("arbeitnow", fetch_arbeitnow),
              ("himalayas", fetch_himalayas), ("jobicy", fetch_jobicy), ("hn-hiring", fetch_hn_hiring)]


def fetch_open_feeds():
    for name, fn in OPEN_FEEDS:
        n = 0
        try:
            for j in fn():
                if j["date"] and j["title"]:
                    n += 1
                    yield j
        except Exception as e:                                           # one feed being down never stops the run
            print(f"feed failed {name}: {type(e).__name__}", file=sys.stderr)
        print(f"  feed {name}: {n} postings")


def _t500_post(path, body):
    last = None
    for host in CFG["talent500_api"]:                         # first host that answers wins (the .com alias does not always resolve)
        try:
            req = urllib.request.Request(host + path, data=json.dumps(body).encode(), headers={**UA, "Accept": "application/json", "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=25) as r:
                return json.loads(r.read())
        except Exception as e:
            last = e
    raise last


def _t500_get(path):
    last = None
    for host in CFG["talent500_api"]:
        try:
            return json.loads(get(host + path))
        except Exception as e:
            last = e
    raise last


def fetch_talent500(plan, st):
    """Talent500 (GCC / MNC jobs in India). The search API only lists title/company/city, so the full posting (description, skills,
    experience range, open date) is fetched once per new job and kept in state['t500'] between runs."""
    cache, today = st["t500"], datetime.now(timezone.utc)
    listed = {}
    for skill, kind, place in plan:
        code = COUNTRY_CODES.get(place, {}).get("talent500") if kind == "country" else None
        if not code:
            continue
        after = []
        for page in range(CFG["talent500_pages"]):
            try:
                d = _t500_post("/api/v4/jobs/search/", {"company_id": [], "location": "", "skills": [skill], "is_remote": True, "offset": page * 20,
                                                          "limit": 20, "country": code, "search_after": after})
            except Exception as e:
                print(f"talent500 search failed for '{skill}': {type(e).__name__}", file=sys.stderr)
                break
            for j in d.get("data", []):
                if j.get("status") == "open" and j.get("is_active", True):
                    listed.setdefault(j["id"], j)
            after = d.get("search_after") or []
            if len(d.get("data", [])) < 20 or not after:
                break
            time.sleep(0.2)
    todo = [i for i in listed if i not in cache][:CFG["talent500_max_details"]]

    def detail(i):
        try:
            return i, _t500_get(f"/api/jobs/{i}/")
        except Exception:
            return i, None
    with cf.ThreadPoolExecutor(6) as ex:
        for i, d in ex.map(detail, todo):
            if not d or d.get("status") not in (None, "open") or not d.get("is_active", True):
                continue
            skills = ", ".join((d.get("primary_skills") or []) + (d.get("secondary_skills") or []))
            lo, hi = d.get("min_experience_years"), d.get("max_experience_years")
            exp = f" Experience required: {lo}-{hi} years." if lo is not None and hi is not None else ""
            dt = max((x for x in (parse_dt(d.get("open_date")), parse_dt(d.get("published_at"))) if x), default=None)
            c = listed[i].get("company") or {}
            cache[i] = dict(company=c.get("name") or "Unknown", title=clean(d.get("title")), url=d.get("job_url") or f"https://talent500.com/jobs/{c.get('slug','')}/{d.get('slug','')}/",
                            loc=d.get("location") or listed[i].get("location") or "", date=dt.isoformat() if dt else None,
                            desc=clean(d.get("description")) + f" Skills: {skills}." + exp, mode="remote" if d.get("is_remote") else "", seen=today.isoformat())
    for i in listed:
        if i in cache:
            cache[i]["seen"] = today.isoformat()
            c = dict(cache[i]); c.pop("seen", None)
            yield dict(c, id=f"t5:{i}", date=parse_dt(c["date"]))
    for i in [i for i, c in cache.items() if (today - (parse_dt(c.get("seen")) or today)).days > CFG["talent500_cache_days"]]:
        del cache[i]


def workday_due():
    return DRY or int(time.time() // 60) % WORKDAY_EVERY_MIN < 10     # the run that starts on the hour


def jsearch_due():
    return bool(JSEARCH_KEY) and (DRY or (int(time.time() // 60) % JSEARCH_EVERY_MIN) < 10)


def fetch_jsearch(plan):
    for q, kind, place in plan:
        code = COUNTRY_CODES.get(place, {}).get("jsearch") if kind == "country" else None
        if not code:
            continue
        qs = up.urlencode({"query": f"{q} in {place.title()}", "page": 1, "num_pages": 1, "country": code, "date_posted": "3days"})
        req = urllib.request.Request(f"https://jsearch.p.rapidapi.com/search?{qs}",
                                     headers={"X-RapidAPI-Key": JSEARCH_KEY, "X-RapidAPI-Host": "jsearch.p.rapidapi.com", **UA})
        try:
            data = json.loads(urllib.request.urlopen(req, timeout=30).read())
        except Exception as e:
            print(f"jsearch failed for '{q}': {type(e).__name__}", file=sys.stderr)
            continue
        for j in data.get("data", []):
            jl = ", ".join(x for x in (j.get("job_city"), j.get("job_state"), place.title() if (j.get("job_country") or "").lower() == code else j.get("job_country")) if x and x != "null")
            yield dict(id=f"js:{j['job_id']}", company=j.get("employer_name") or "Unknown", title=clean(j.get("job_title")),
                       url=j.get("job_apply_link", ""), loc=jl or ("Remote" if j.get("job_is_remote") else place.title()),
                       date=parse_dt(j.get("job_posted_at_datetime_utc")), desc=f"{clean(j.get('job_description'))[:3000]} {q}",
                       salary=money(j.get("job_min_salary"), j.get("job_max_salary"), j.get("job_salary_currency") or "", (j.get("job_salary_period") or "").lower()[:4]),
                       mode="remote" if j.get("job_is_remote") else "")
        time.sleep(0.5)


def jooble_due():
    return bool(JOOBLE_KEY) and (DRY or (int(time.time() // 60) % JOOBLE_EVERY_MIN) < 10)


def _jooble_date(v):
    """'2026-12-10T00:00:00.0000000' (7 fractional digits, no zone) -> aware UTC datetime"""
    v = re.sub(r"(\.\d{6})\d+", r"\1", str(v or ""))
    return parse_dt(v if re.search(r"(Z|[+-]\d\d:?\d\d)$", v) else v + "+00:00") if v else None


def fetch_jooble(plan):
    """Jooble aggregates many job boards (incl. Indian ones). Snippets are short, so a match needs the skill in the title."""
    seen = set()
    for q, kind, place in plan:
        where = place.title() if kind == "country" else place if kind == "raw" else ""
        body = json.dumps({"keywords": q, "location": where, "page": "1"}).encode()
        req = urllib.request.Request(f"https://jooble.org/api/{up.quote(JOOBLE_KEY, safe='')}", data=body,
                                     headers={"Content-Type": "application/json", **UA})
        try:
            data = json.loads(urllib.request.urlopen(req, timeout=30).read())
        except Exception as e:
            print(f"jooble failed for '{q}': {type(e).__name__}", file=sys.stderr)
            if getattr(e, "code", 0) in (401, 403, 429):
                return                                 # bad key / quota used up: stop calling
            continue
        for j in data.get("jobs", []):
            link = j.get("link", "")
            jid_ = str(j.get("id") or hashlib.sha1(link.encode()).hexdigest()[:12])
            if not link or jid_ in seen:
                continue
            seen.add(jid_)
            yield dict(id=f"jb:{jid_}", company=clean(j.get("company")) or "Unknown", title=clean(j.get("title")), url=link,
                       loc=clean(j.get("location")) or where, date=_jooble_date(j.get("updated")), desc=clean(j.get("snippet")),
                       salary=clean(j.get("salary")))
        time.sleep(0.5)


def adzuna_due():
    if not (ADZUNA_ID and ADZUNA_KEY):
        return False
    return DRY or (int(time.time() // 60) % ADZUNA_EVERY_MIN) < 10     # one 10-minute window per period (runs are every 5 min)


def fetch_adzuna(plan):
    """Adzuna, newest first, in each user's own country. Snippets are short, so the searched skill is appended to desc as a match hint."""
    for q, kind, place in plan:
        code = COUNTRY_CODES.get(place, {}).get("adzuna") if kind == "country" else None
        if not code:
            continue
        qs = up.urlencode({"app_id": ADZUNA_ID, "app_key": ADZUNA_KEY, "results_per_page": 50, "what": q,
                           "max_days_old": WINDOW_DAYS, "sort_by": "date", "content-type": "application/json"})
        try:
            data = json.loads(get(f"https://api.adzuna.com/v1/api/jobs/{code}/search/1?{qs}"))
        except Exception as e:
            print(f"adzuna failed for '{q}': {type(e).__name__}", file=sys.stderr)    # never print the URL (contains the key)
            continue
        for j in data.get("results", []):
            area = (j.get("location") or {}).get("area") or []
            yield dict(id=f"az:{j['id']}", company=(j.get("company") or {}).get("display_name") or "Unknown",
                       title=clean(j.get("title")), url=j.get("redirect_url", ""),
                       loc=", ".join(area) or (j.get("location") or {}).get("display_name", ""),
                       date=parse_dt(j.get("created")), desc=f"{clean(j.get('description'))} {q}",
                       salary=money(j.get("salary_min"), j.get("salary_max"), ADZUNA_CUR.get(code, ""), "yr") if j.get("salary_is_predicted") != "1" else "")
        time.sleep(0.5)


# ---------------- company discovery (the starting list in companies.json grows by itself) ----------------
STATE_FILE = BASE / "state" / "discovered.json"
ATS_PROBE = {"gh": "https://boards-api.greenhouse.io/v1/boards/{}/jobs", "lv": "https://api.lever.co/v0/postings/{}?mode=json&limit=1",
             "ab": "https://api.ashbyhq.com/posting-api/job-board/{}"}
ATS_FETCH = {"gh": fetch_gh, "lv": fetch_lv, "ab": fetch_ab}
ATS_URL = re.compile(r"(?:boards(?:-api)?\.greenhouse\.io/(?:v1/boards/)?|job-boards\.greenhouse\.io/)([a-z0-9_-]+)|jobs\.lever\.co/([a-z0-9_-]+)|jobs\.ashbyhq\.com/([a-z0-9_-]+)", re.I)
_CORP = re.compile(r"\b(pvt|private|ltd|limited|inc|llc|llp|corp|corporation|gmbh|co|company|technologies|technology|software|solutions|services|india)\b\.?", re.I)


def load_state():
    try:
        st = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        st = {}
    return {"found": {k: list(st.get("found", {}).get(k, [])) for k in ATS_PROBE}, "tried": dict(st.get("tried", {})), "t500": dict(st.get("t500", {}))}


def save_state(st):
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(st, indent=1), encoding="utf-8")
    except Exception as e:
        print(f"could not save discovery state: {type(e).__name__}", file=sys.stderr)


def slug_candidates(name):
    words = re.findall(r"[a-z0-9]+", _CORP.sub(" ", name.lower()))
    return [x for x in dict.fromkeys(["".join(words), "-".join(words)]) if words and len(x) >= 3]


def probe_company(name):
    """Does this company run a Greenhouse / Lever / Ashby board? Returns [(kind, slug)]."""
    found = []
    for slug in slug_candidates(name):
        for kind, url in ATS_PROBE.items():
            try:
                data = json.loads(get(url.format(slug), timeout=8))
            except Exception:
                continue
            if (data.get("jobs") if isinstance(data, dict) else data):
                found.append((kind, slug))
        if found:
            break
    return found


def discover(jobs, known, st):
    """New (kind, slug) boards from (1) ATS links inside aggregator postings and (2) probing aggregator company names. Updates st."""
    new = []
    for j in jobs:
        for m in ATS_URL.finditer(j.get("url", "")):
            for kind, slug in zip(("gh", "lv", "ab"), m.groups()):
                if slug and (kind, slug.lower()) not in known and (kind, slug.lower()) not in new:
                    new.append((kind, slug.lower()))
    now = time.time()
    names = []
    for j in jobs:
        n = j["company"].strip()
        t = st["tried"].get(n.lower())
        if n and n != "Unknown" and (t is None or now - t > DISCOVER_RETRY_DAYS * 86400) and n.lower() not in [x.lower() for x in names]:
            names.append(n)
    names = names[:DISCOVER_MAX]
    with cf.ThreadPoolExecutor(10) as ex:
        for n, hits in zip(names, ex.map(probe_company, names)):
            st["tried"][n.lower()] = now
            for kind, slug in hits:
                if (kind, slug) not in known and (kind, slug) not in new:
                    new.append((kind, slug))
    for kind, slug in new:
        if slug not in st["found"][kind]:
            st["found"][kind].append(slug)
    return new


def collect(users=()):
    comps = json.loads((BASE / "companies.json").read_text())
    st = load_state()
    for k in ATS_PROBE:                                       # boards found by earlier runs join the starting list
        comps[k] = list(dict.fromkeys(comps.get(k, []) + st["found"][k]))
    sr_codes = country_codes(users, "smartrecruiters") or (["in"] if not users else [])
    tasks = [(ATS_FETCH[k], s) for k in ATS_PROBE for s in comps.get(k, [])] + \
            [(lambda s, c=c: fetch_sr(s, c), s) for s in comps.get("sr", []) for c in sr_codes]
    places = user_countries(users)
    if workday_due():
        tasks += [(lambda s: fetch_wd(s, places), s) for s in comps.get("wd", [])]
    tasks += [(lambda s: fetch_amazon(s, places), s) for s in comps.get("amazon", [])]

    def run(t):
        try:
            return list(t[0](t[1]))
        except Exception as e:
            print(f"source failed {getattr(t[0], '__name__', 'sr')}:{t[1]}: {str(e)[:60]}", file=sys.stderr)
            return []
    out = {}
    with cf.ThreadPoolExecutor(10) as ex:
        for lst in ex.map(run, tasks):
            for j in lst:
                out.setdefault(j["id"], j)
    agg = {}                                                  # aggregator postings (they reveal new companies)
    if adzuna_due():
        for j in fetch_adzuna(search_plan(users, ADZUNA_MAX_QUERIES)):
            agg.setdefault(j["id"], j)
        print(f"adzuna: {len(agg)} postings")
    plan = search_plan(users, WORKABLE_MAX_QUERIES)
    if plan:
        n0 = len(agg)
        for j in fetch_workable(plan):
            if j["date"]:
                agg.setdefault(j["id"], j)
        print(f"workable: {len(agg) - n0} postings from {len(plan)} searches")
    plan = search_plan(users, CFG["talent500_max_queries"], query=lambda s: s)
    if plan:
        n0 = len(agg)
        for j in fetch_talent500(plan, st):
            if j["date"]:
                agg.setdefault(j["id"], j)
        print(f"talent500: {len(agg) - n0} postings from {len(plan)} searches ({len(st['t500'])} cached)")
    n0 = len(agg)
    for j in list(fetch_open_feeds()) + list(fetch_jobicy_skills(users)):
        agg.setdefault(j["id"], j)
    print(f"open feeds + hiring posts: {len(agg) - n0} postings")
    if jooble_due():
        n0 = len(agg)
        for j in fetch_jooble(search_plan(users, CFG.get("jooble_max_queries", 4))):
            if j["date"]:
                agg.setdefault(j["id"], j)
        print(f"jooble: {len(agg) - n0} postings")
    if jsearch_due():
        n0 = len(agg)
        for j in fetch_jsearch(search_plan(users, JSEARCH_MAX_QUERIES)):
            if j["date"]:
                agg.setdefault(j["id"], j)
        print(f"jsearch: {len(agg) - n0} postings")
    for j in agg.values():
        out.setdefault(j["id"], j)
    known = {(k, s.lower()) for k in ATS_PROBE for s in comps.get(k, [])}
    new = discover(list(agg.values()), known, st)
    if new:
        n0 = len(out)
        with cf.ThreadPoolExecutor(8) as ex:
            for lst in ex.map(run, [(ATS_FETCH[k], s) for k, s in new]):
                for j in lst:
                    out.setdefault(j["id"], j)
        print(f"discovered {len(new)} new company boards ({', '.join(f'{k}:{s}' for k, s in new[:8])}) -> +{len(out) - n0} postings")
    save_state(st)
    return list(out.values())


# ---------------- matching ----------------
def loc_match(jloc, wanted):
    jl = (jloc or "").lower().strip()
    groups = [LOC_GROUPS[w] for w in wanted if w in LOC_GROUPS]
    for w in wanted:
        if w in LOC_GROUPS:
            if LOC_GROUPS[w].search(jl):
                return True
        elif w == "remote":
            if REMOTE_ANY.search(jl) or re.fullmatch(r"(fully |100% )?remote( ?\(?(any ?where|global)\)?)?", jl) or \
                    ("remote" in jl and (not groups or any(g.search(jl) for g in groups))):
                return True
        elif w in ("anywhere", "worldwide", "global", "any"):
            return True
        elif any(a in jl for a in LOC_ALIAS.get(w, [w])):
            return True
    return False


_EXP_CTX = re.compile(r"experience|exp\b|expertise|hands[- ]on|proficien|background|skilled|working|worked|relevant", re.I)
_NOT_REQ = re.compile(r"(last|past|over|more than|nearly|almost)\s+\d+\+?\s*years|founded|\byears? (ago|old)\b|for \d+\+?\s*years (now|and counting)|"
                      r"in business|since \d{4}|(celebrat|mark)\w*\s+\d+\s*years|\d+\s*years of (growth|innovation|history|excellence)", re.I)


_STRICT = re.compile(r"minimum|at least|must have|must possess|required|mandatory|should have", re.I)
_NUMWORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "twelve": 12, "fifteen": 15}
_NW = "|".join(_NUMWORDS)
_NW_YEARS = re.compile(rf"\b(?:{_NW})\b(?:\s*\+)?(?:\s*(?:-|–|to)\s*(?:(?:{_NW})\b|\d{{1,2}}))?\s*(?:years|yrs|year)\b", re.I)


def _digits(text):
    """'five years' -> '5 years', 'three to five years' -> '3 to 5 years' (only where a year count follows)."""
    return _NW_YEARS.sub(lambda m: re.sub(rf"\b({_NW})\b", lambda w: str(_NUMWORDS[w.group(1).lower()]), m.group(0), flags=re.I), text)


_MINMAX = re.compile(r"\b(?:min(?:imum)?\.?)\s*(\d{1,2})\s*(?:years|yrs|year)?\s*(?:to|-|–)\s*(?:max(?:imum)?\.?)?\s*(?:of\s*)?(\d{1,2})\s*(?:years|yrs|year)\b", re.I)


def years_fit(text, lo_u, hi_u, tol=1):
    """Experience asked by the posting vs the user's range [lo_u, hi_u]. Returns a label of what the POSTING asks, or None to reject.
    * only counts 'N years' next to experience wording; ignores company history ('10 years in business', 'over the last 5 years')
    * reads number words ('five years') and 'min 1 yrs to max of 2 yrs'
    * 'minimum / at least / required' asks get no tolerance above hi_u; other asks may be `tol` years above it
    * an explicit range ('0-2 years') must reach the user's lower bound, so junior roles are not sent to experienced users"""
    text = _MINMAX.sub(lambda m: f"{m.group(1)}-{m.group(2)} years of experience", _digits(text))
    rng = []
    for m in re.finditer(r"(\d{1,2})\s*(\+)?\s*(?:(?:-|–|to)\s*(\d{1,2}))?\s*\+?\s*(?:years|yrs|year)", text, re.I):
        win = text[max(0, m.start() - 70): m.end() + 70]
        if not _EXP_CTX.search(win) or _NOT_REQ.search(win):
            continue
        lo = int(m.group(1))
        if lo > 20:
            continue
        hi = int(m.group(3)) if m.group(3) else (lo + 10 if m.group(2) or "+" in m.group(0) else lo)
        rng.append((lo, hi, bool(_STRICT.search(text[max(0, m.start() - 40): m.end()])), bool(m.group(3))))
    if not rng:
        return "not stated"
    if any(lo > hi_u + (0 if strict or is_range else tol) for lo, _, strict, is_range in rng):   # an explicit range ('6-9 yrs') is a real requirement: no tolerance
        return None
    if not any(lo <= hi_u + tol and hi >= (lo_u if is_range else lo_u - 1) for lo, hi, _, is_range in rng):
        return None
    lo, hi, _, is_range = max(rng, key=lambda r: r[0])                      # the main requirement = the highest ask
    asks = f"{lo}-{hi}" if is_range else f"{lo}+" if hi > lo else f"{lo}"
    return f"asks {asks} yrs (you: {lo_u}-{hi_u})"


def evaluate(job, u, regs):
    """Returns (result, reason). result is (fit, hits, score) on a match, else None with the filter that rejected it."""
    lo, hi = u["exp"]
    title = job["title"]
    if hi <= CFG["block_hard_up_to_years"] and SENIOR_HARD.search(title):
        return None, "seniority"
    if hi <= CFG["block_lead_up_to_years"] and SENIOR_LEAD.search(title):
        return None, "seniority"
    if hi <= CFG["block_senior_up_to_years"] and SENIOR_SOFT.search(title):
        return None, "seniority"
    if lo >= 1 and JUNIOR.search(title):
        return None, "junior"
    if hi <= CFG["block_level_up_to_years"] and LEVEL_HIGH.search(title):
        return None, "seniority"
    if not loc_match(job["loc"], u["locs"]):
        return None, "location"
    skills_txt = " ".join(regs)
    for block, exempt in ROLE_BLOCK:
        if block.search(title) and not (exempt and exempt.search(skills_txt)):
            return None, "not-a-dev-role"
    t_hits = [s for s, r in regs.items() if r.search(title)]
    if not t_hits and TECH_RX.search(title):
        return None, "other-stack"
    counts = {s: len(r.findall(job["desc"])) for s, r in regs.items()}
    d_hits = [s for s, c in counts.items() if c]
    primary = list(regs)[:2]                       # the skills the user listed first = their core stack
    core_cnt = sum(counts[p] for p in primary)
    need = min(2, len(regs))                       # distinct skills the description must show when the title has none
    all_cnt = sum(counts.values())                 # any of the user's skills counts, not just the first two they listed
    strong_desc = all_cnt >= 2 and len(d_hits) >= need
    desc_ok = strong_desc and (GENERIC.search(title) or (TECHY.search(title) and len(d_hits) >= min(2, len(regs))))
    if not (t_hits or desc_ok):
        return None, "weak-skill-match"
    fit = years_fit(job["desc"] + " " + title, lo, hi, tol=0 if (hi <= CFG["strict_senior_up_to_years"] and SENIOR_SOFT.search(title)) else CFG["years_tolerance"])
    if fit is None:
        return None, "experience"
    if fit == "not stated" and hi <= CFG["strict_senior_up_to_years"] and SENIOR_SOFT.search(title):
        return None, "seniority"                   # 'Senior' with no stated years is usually 5+
    hits = list(dict.fromkeys(t_hits + d_hits))
    score = len(t_hits) * 3 + len(d_hits) + min(core_cnt, 6) // 2
    pct = round(100 * (0.5 * len(hits) / len(regs) + 0.3 * bool(t_hits) + 0.2 * min(core_cnt, 4) / 4))   # skills covered + in title + how central
    if pct < CFG.get("min_match_pct", 0):          # huge pasted skill lists would otherwise match anything that mentions two of them
        return None, "low-match"
    return (fit, hits, score, pct), "ok"


def match(job, u, regs):
    return evaluate(job, u, regs)[0]


def ago(d):
    m = max(int((datetime.now(timezone.utc) - d).total_seconds() / 60), 0)
    return f"{m}m ago" if m < 60 else f"{m // 60}h ago" if m < 48 * 60 else f"{m // 1440}d ago"


_VOCAB_RX = {}


def also_asks(j, regs, n=4):
    """Skills the posting asks for that are not in the user's profile (from the live vocabulary: rules.json + every user's skills)."""
    found = []
    for t in VOCAB:
        if any(r.search(t) for r in regs.values()):
            continue
        rx = _VOCAB_RX.setdefault(t, words_rx(skill_variants(t)))
        c = len(rx.findall(j["desc"]))
        if c:
            found.append((c, t))
    return [t for _, t in sorted(found, reverse=True)[:n]]


MODE_ICON = {"Remote": "🏠 Remote", "Hybrid": "🔀 Hybrid", "On-site": "🏢 On-site"}


def fmt(j, fit, hits, pct, tags=(), asks=()):
    nl = chr(10)
    hot = "🔥 NEW · " if (datetime.now(timezone.utc) - j["date"]) < timedelta(hours=3) else ""
    tag = (" · ".join(tags) + nl) if tags else ""
    mode = MODE_ICON.get(work_mode(j), "")
    sal = j.get("salary") or find_salary(j["desc"])
    lines = [f'{tag}{hot}<b>{html.escape(j["title"])}</b>',
             f'🏢 {html.escape(j["company"].replace("-", " ").title())}' + (f" · {mode}" if mode else ""),
             f'📍 {html.escape(j["loc"] or "see posting")}']
    if sal:
        lines.append(f"💰 {html.escape(sal)}")
    lines.append(f'🎯 Match {pct}% · {html.escape(", ".join(hits[:6]))}')
    if asks:
        lines.append(f'🧩 Also asks: {html.escape(", ".join(asks))}')
    lines.append(f'⏱ Experience: {"not stated in posting" if fit == "not stated" else fit} | Posted {ago(j["date"])}')
    return nl.join(lines)


def main():
    if DRY:
        users = json.loads((BASE / "sample_users.json").read_text())
    elif not (WORKER and API_SECRET and TOKEN):
        print("WORKER_URL / API_SECRET / TELEGRAM_BOT_TOKEN not set yet - nothing to do"); return
    else:
        users = api("/api/users")
    if not users:
        print("no active users"); return
    for u in users:                                   # 'spring boot' / 'springboot' / 'spring-boot' are one skill; first typed wins
        seen = set()
        u["skills"] = [s for s in u["skills"] if not ((k := skill_key(s)) in seen or seen.add(k))]
    set_vocab(users)                                  # every user's own skills extend the tech vocabulary
    jobs = collect(users)
    now = datetime.now(timezone.utc)
    fresh = [j for j in jobs if j["date"] and now - j["date"] <= timedelta(days=WINDOW_DAYS)]
    print(f"fetched {len(jobs)} live postings, {len(fresh)} posted in last {WINDOW_DAYS} days, {len(users)} active users")
    for u in users:
        regs = {s: skill_re(s) for s in u["skills"]}
        sent = set(u["sent"])
        todo = []
        why = {}
        for j in fresh:
            if jid(j["id"]) in sent or ckey(j) in sent:
                why["already-sent"] = why.get("already-sent", 0) + 1
                continue
            m, reason = evaluate(j, u, regs)
            if not m:
                why[reason] = why.get(reason, 0) + 1
                continue
            tags = admin_tags(j)
            if tags and not u.get("owner"):
                continue                      # consultancy / client / immediate-joiner posts are admin-only
            todo.append((m[2] + (100 if tags else 0), j["date"], j, m[0], m[1], tags, m[3]))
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
        top = ", ".join(f"{k} {v}" for k, v in sorted(why.items(), key=lambda kv: -kv[1])[:5])
        print(f"  user ...{str(u['chat'])[-2:]}: {len(todo)} new matches | filtered out: {top or 'none'}")
        if not todo:
            continue
        add = []
        n_sent = 0
        if len(todo) > MAX_PER_RUN:
            tg_send(u["chat"], f"<b>{len(todo)} new jobs match your profile</b> - sending the {MAX_PER_RUN} best now, the rest in the next run.")
        ublocked = []
        for _, _, j, fit, hits, tags, pct in todo[:MAX_PER_RUN]:
            ok = tg_send(u["chat"], fmt(j, fit, hits, pct, tags, also_asks(j, regs)), j["url"])
            if ok is False:
                ublocked.append(u["chat"]); break
            if ok is None:
                break                              # temporary Telegram problem: keep what was sent, retry the rest next run
            add.append(jid(j["id"])); add.append(ckey(j)); add.extend(extra.get(jid(j["id"]), [])); n_sent += 1; time.sleep(1.1)
        print(f"  user ...{str(u['chat'])[-2:]}: sent {n_sent}")
        if not DRY and (add or ublocked):          # save after every user so a later failure never causes repeats
            try:
                api("/api/sent", {"updates": [{"chat": u["chat"], "add": add}] if add else [], "blocked": ublocked})
            except Exception as e:
                print(f"could not save sent state for user ...{str(u['chat'])[-2:]}: {type(e).__name__}", file=sys.stderr)


if __name__ == "__main__":
    main()
