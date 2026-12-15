// Run: node worker/test/access.test.mjs   (in-memory stand-ins for D1 + Telegram; no network)
import worker from "../worker.js";
const users = new Map(), meta = new Map(); let calls = [];
const row = (u) => u ? { ...u } : null;
const DB = { prepare(sql) { return { _b: [], bind(...a) { this._b = a; return this; },
  async first() {
    if (/SELECT \* FROM users WHERE chat/.test(sql)) return row(users.get(this._b[0])) || null;
    if (/COUNT\(\*\)/.test(sql) && /ready=1/.test(sql)) return { n: [...users.values()].filter(u => u.ready && !u.paused && u.status === "approved" && (u.expires === 0 || u.expires > this._b[0])).length };
    if (/COUNT\(\*\)/.test(sql)) return { n: [...users.values()].filter(u => u.status === "pending").length };
    if (/SELECT v FROM meta/.test(sql)) return meta.has(this._b[0]) ? { v: meta.get(this._b[0]) } : null;
    if (/SELECT (skills|locs) FROM users WHERE chat/.test(sql)) { const u = users.get(this._b[0]); const c = /SELECT skills/.test(sql) ? "skills" : "locs"; await Promise.resolve(); return u ? { [c]: u[c] } : null; }
    if (/SELECT sent FROM users/.test(sql)) { const u = users.get(this._b[0]); return u ? { sent: u.sent } : null; } },
  async run() {
    if (/INSERT INTO users/.test(sql)) { const [chat,name,username,skills,exp_lo,exp_hi,locs,step,ready,paused,sent,status,expires,reminded,requested] = this._b; users.set(chat,{chat,name,username,skills,exp_lo,exp_hi,locs,step,ready,paused,sent,status,expires,reminded,requested,updated:Date.now()}); }
    else if (/INSERT INTO meta/.test(sql)) meta.set(this._b[0], this._b[1]);
    else if (/DELETE FROM meta/.test(sql)) meta.delete(this._b[0]);
    else if (/DELETE FROM users/.test(sql)) { const u = users.get(this._b[0]); if (u && u.status === "approved") users.delete(this._b[0]); }
    else if (/SET status='expired'/.test(sql)) { Object.assign(users.get(this._b[0]), { status: "expired", paused: 1 }); }
    else if (/SET reminded=1/.test(sql)) users.get(this._b[0]).reminded = 1;
    else if (/UPDATE users SET (skills|locs)=/.test(sql)) { const c = /SET skills/.test(sql) ? "skills" : "locs"; const [val, , chat, old] = this._b; const u = users.get(chat); if (u && u[c] === old) { u[c] = val; return { meta: { changes: 1 } }; } return { meta: { changes: 0 } }; }
    else if (/UPDATE users SET sent/.test(sql)) users.get(this._b[1]).sent = this._b[0];
    else if (/SET paused=1/.test(sql)) users.get(this._b[0]).paused = 1; },
  async all() { const all = [...users.values()];
    if (/ORDER BY updated/.test(sql)) return { results: all.slice(0, 20) };
    if (/expires>0 AND expires<=\?/.test(sql)) return { results: all.filter(u => u.status === "approved" && u.expires > 0 && u.expires <= this._b[0]) };
    if (/reminded=0/.test(sql)) return { results: all.filter(u => u.status === "approved" && u.expires > this._b[0] && u.expires <= this._b[1] && !u.reminded) };
    return { results: all.filter(u => u.ready && !u.paused && u.status === "approved" && (u.expires === 0 || u.expires > this._b[0])) }; } }; },
  async batch(s) { for (const x of s) await x.run(); } };
let ghCalls = [];
globalThis.fetch = async (url, o) => { if (String(url).includes("api.github.com")) { ghCalls.push({ url, h: o.headers, b: o.body }); return { ok: true, json: async () => ({}) }; } calls.push({ m: url.split("/").pop(), b: JSON.parse(o.body) }); return { ok: true, json: async () => ({ ok: true }) }; };
const env = { DB, TELEGRAM_BOT_TOKEN: "x", WEBHOOK_SECRET: "w", API_SECRET: "a", OWNER_CHAT_ID: "1000" };
let uid = 1; const post = (u) => worker.fetch(new Request("https://x/webhook", { method: "POST", headers: { "x-telegram-bot-api-secret-token": "w" }, body: JSON.stringify({ update_id: uid++, ...u }) }), env);
const msg = (id, t, name = "U" + id) => ({ message: { chat: { id, type: "private" }, from: { id, first_name: name, username: "u" + id }, text: t } });
const cb = (id, d) => ({ callback_query: { id: "c", data: d, from: { id, first_name: "U" }, message: { chat: { id, type: "private" }, message_id: 9 } } });
const to = (id) => calls.filter(c => String(c.b.chat_id) === String(id));
const texts = (id) => to(id).map(c => c.b.text || "").join(" | ");
const api = async () => (await (await worker.fetch(new Request("https://x/api/users", { headers: { authorization: "Bearer a" } }), env)).json());
let ok = true; const check = (n, c) => { console.log(c ? "PASS" : "FAIL", n); if (!c) ok = false; };
const cron = async () => { const p = []; await worker.scheduled({}, env, { waitUntil: (x) => p.push(x) }); await Promise.all(p); };

await post(msg(1000, "/start", "Owner")); check("owner goes straight to setup (no approval)", users.get("1000").status === "approved" && texts(1000).includes("Welcome"));
calls = []; await post(msg(2000, "/start", "Ravi"));
check("stranger gets 'private bot / request sent'", texts(2000).includes("private") && users.get("2000").status === "pending");
check("owner notified with day buttons", texts(1000).includes("New access request") && JSON.stringify(to(1000)[0].b.reply_markup).includes("a:2000:7") && JSON.stringify(to(1000)[0].b.reply_markup).includes("a:2000:c"));
calls = []; await post(msg(2000, "hello")); await post(msg(2000, "/start"));
check("repeat messages do NOT re-notify owner", to(1000).length === 0 && texts(2000).includes("waiting"));
calls = []; await post(cb(2000, "s:java")); check("pending user's buttons are refused", JSON.stringify(calls).includes("Access is not active") && JSON.parse(users.get("2000").skills).length === 0);
calls = []; await post(cb(2000, "a:2000:90")); check("SPOOF: stranger cannot self-approve", JSON.stringify(calls).includes("Not allowed") && users.get("2000").status === "pending");
calls = []; await post(msg(2000, "/grant 2000 365")); check("SPOOF: /grant by stranger ignored", users.get("2000").status === "pending");
calls = []; await post(cb(1000, "a:2000:7"));
const d7 = (users.get("2000").expires - Date.now()) / 86400000;
check("owner approves 7 days -> approved, expires in ~7d", users.get("2000").status === "approved" && d7 > 6.99 && d7 <= 7.01);
check("user told the approval", texts(2000).includes("Access approved for 7 days"));
calls = []; await post(msg(2000, "/start")); check("approved user can set up", texts(2000).includes("Welcome"));
await post(cb(2000, "s:java")); await post(cb(2000, "s:_done")); await post(cb(2000, "e:3-4")); await post(cb(2000, "l:india")); calls = []; await post(cb(2000, "l:_done"));
check("setup finished + shows access end date", users.get("2000").ready === 1 && texts(2000).includes("Access until"));
check("API includes approved user", (await api()).some(u => u.chat === "2000"));
await post(cb(1000, "a:2000:c")); await post(msg(1000, "3"));
const d3 = (users.get("2000").expires - Date.now()) / 86400000; check("custom 3 days works", d3 > 2.99 && d3 <= 3.01);
await post(cb(1000, "a:abc:7")); check("invalid chat id rejected", !users.has("abc"));
users.get("2000").expires = Date.now() + 3600000; calls = []; await cron();
check("1-day reminder sent to user and owner", texts(2000).includes("ends on") && texts(1000).includes("ending within 24h"));
calls = []; await cron(); check("reminder sent only once", to(2000).length === 0);
users.get("2000").expires = Date.now() - 1000; calls = []; await cron();
check("expired automatically + both notified", users.get("2000").status === "expired" && texts(2000).includes("access has ended") && texts(1000).includes("Access expired"));
check("API excludes expired user", !(await api()).some(u => u.chat === "2000"));
calls = []; await post(cb(2000, "m:resume")); check("expired user's buttons refused", JSON.stringify(calls).includes("Access is not active"));
calls = []; await post(msg(2000, "/start")); check("expired user cannot instantly re-request (24h cooldown)", users.get("2000").status === "expired" && texts(2000).includes("request it again"));
users.get("2000").requested = Date.now() - 2 * 86400000; calls = []; await post(msg(2000, "/start"));
check("after 24h can re-request -> owner notified again", users.get("2000").status === "pending" && texts(1000).includes("New access request"));
await post(msg(3000, "/start", "Eve")); await post(cb(1000, "a:3000:b")); calls = [];
await post(msg(3000, "/start")); await post(msg(3000, "anything")); check("blocked user is silently ignored", to(3000).length === 0 && users.get("3000").status === "blocked");
await post(msg(4000, "/start", "Dan")); calls = []; await post(cb(1000, "a:4000:d")); check("deny notifies user", users.get("4000").status === "denied" && texts(4000).includes("not approved"));
await post(cb(1000, "a:2000:30")); await post(msg(1000, "/revoke 2000")); check("/revoke ends access", users.get("2000").status === "revoked");
calls = []; await post(msg(1000, "/admin")); check("/admin lists users with grant/revoke buttons", JSON.stringify(calls).includes("u:e:2000") && JSON.stringify(calls).includes("u:r:2000"));
calls = []; await post(msg(1000, "/revoke 1000")); check("owner cannot revoke self", users.get("1000").status === "approved");
const dup = { update_id: 99999, ...msg(1000, "/menu") }; const send = () => worker.fetch(new Request("https://x/webhook", { method: "POST", headers: { "x-telegram-bot-api-secret-token": "w" }, body: JSON.stringify(dup) }), env);
calls = []; await send(); const n1 = calls.length; await send(); check("duplicate Telegram update processed once", calls.length === n1 && n1 > 0);
let r = await worker.fetch(new Request("https://x/api/users", { headers: { authorization: "Bearer nope" } }), env); check("API rejects wrong secret", r.status === 403);
r = await worker.fetch(new Request("https://x/webhook", { method: "POST", headers: { "x-telegram-bot-api-secret-token": "bad" }, body: "{}" }), env); check("webhook rejects wrong secret", r.status === 403);

// ---- friendly 2-tap setup flow ----
uid = 200000;
await post(msg(5000, "/start", "Asha")); await post(cb(1000, "a:5000:30")); calls = [];
await post(msg(5000, "/start", "Asha"));
check("start shows role presets (one-tap) + 2-step progress", JSON.stringify(calls).includes("r:0") && JSON.stringify(calls).includes("What kind of work do you do") && JSON.stringify(calls).includes("Step 1 of 2"));
calls = []; await post(cb(5000, "r:0"));
check("role 'Java Backend' fills skills and jumps to experience", JSON.parse(users.get("5000").skills).join() === "java,spring boot,microservices,sql" && users.get("5000").step === "exp" && JSON.stringify(calls).includes("How many years"));
check("experience screen: skills shown, step 2 of 2, Back", JSON.stringify(calls).includes("Your skills: java") && JSON.stringify(calls).includes("Step 2 of 2") && JSON.stringify(calls).includes("b:role"));
calls = []; await post(cb(5000, "b:role")); check("Back returns to role screen", users.get("5000").step === "role" && JSON.stringify(calls).includes("r:0"));
await post(cb(5000, "r:0")); calls = []; await post(cb(5000, "e:3-4"));
check("experience tap FINISHES setup (2 taps total)", users.get("5000").ready === 1 && users.get("5000").step === "done" && users.get("5000").exp_lo === 3);
check("location defaulted to India + Remote", JSON.parse(users.get("5000").locs).join() === "india,remote");
check("summary + sample alert + bottom menu shown", JSON.stringify(calls).includes("all set") && JSON.stringify(calls).includes("looks like") && JSON.stringify(calls).includes("resize_keyboard") && JSON.stringify(calls).includes("My settings"));
check("active user visible to the job fetcher", (await api()).some(u => u.chat === "5000"));
calls = []; await post(cb(5000, "m:loc")); check("location is editable later", JSON.stringify(calls).includes("Where do you want to work") && JSON.stringify(calls).includes("b:menu"));
await post(cb(5000, "l:bangalore")); calls = []; await post(cb(5000, "l:_done")); check("saving location returns to summary", users.get("5000").step === "done" && texts(5000).includes("bangalore"));
calls = []; await post(cb(5000, "m:exp")); await post(cb(5000, "e:5-7")); check("editing experience returns to summary (no wizard)", users.get("5000").step === "done" && users.get("5000").exp_lo === 5);
await post(msg(6000, "/start", "Ben")); await post(cb(1000, "a:6000:7")); await post(msg(6000, "/start")); await post(cb(6000, "r:_own")); await post(cb(6000, "s:python")); await post(cb(6000, "s:_done")); await post(cb(6000, "e:_type")); calls = []; await post(msg(6000, "2-3"));
check("typed experience also finishes setup", users.get("6000").ready === 1 && users.get("6000").exp_hi === 3);
calls = []; await post(msg(5000, "⏸ Pause alerts")); check("bottom-menu 'Pause' button works", users.get("5000").paused === 1);
await post(msg(5000, "▶️ Resume alerts")); check("bottom-menu 'Resume' button works", users.get("5000").paused === 0);
calls = []; await post(msg(5000, "❓ Help")); check("Help button explains the bot", texts(5000).includes("How this bot works"));
calls = []; await post(msg(5000, "📋 My settings")); check("My settings button shows profile", texts(5000).includes("Skills:"));
calls = []; await post(msg(1000, "👑 Admin")); check("owner 'Admin' button opens admin list", texts(1000).includes("Admin - users"));
// ---- typing own skills ----
await post(msg(7000, "/start", "Meena")); await post(cb(1000, "a:7000:30")); await post(msg(7000, "/start")); await post(cb(7000, "r:_own"));
check("own-skills button asks the user to type", users.get("7000").step === "await_skills");
calls = []; await post(msg(7000, "java spring boot microservices kafka"));
check("typed WITHOUT commas -> split into real skills", JSON.parse(users.get("7000").skills).join() === "java,spring boot,microservices,kafka");
calls = []; await post(msg(7000, "Elastic Search, SAP CPI, Apache Spark"));
check("typed with commas keeps multi-word skills", JSON.parse(users.get("7000").skills).includes("sap cpi") && JSON.parse(users.get("7000").skills).includes("apache spark"));
check("typed skills appear as tap-to-remove buttons", JSON.stringify(calls).includes("s:sap cpi") && JSON.stringify(calls).includes("✅ sap cpi"));
calls = []; await post(cb(7000, "s:sap cpi")); check("tapping a typed skill removes it", !JSON.parse(users.get("7000").skills).includes("sap cpi"));
await post(msg(8000, "/start", "Raj")); await post(cb(1000, "a:8000:30")); await post(msg(8000, "/start")); calls = [];
await post(msg(8000, "python, django")); check("typing skills on the very first screen is accepted", JSON.parse(users.get("8000").skills).join() === "python,django");
// ---- default (role preset) skills must be removable ----
await post(msg(9000, "/start", "Kiran")); await post(cb(1000, "a:9000:30")); await post(msg(9000, "/start")); await post(cb(9000, "r:0"));
calls = []; await post(cb(9000, "m:skills")); check("preset skills shown as selected", JSON.stringify(calls).includes("✅ Java") && JSON.stringify(calls).includes("✅ SQL"));
calls = []; await post(cb(9000, "s:sql")); check("unticking a preset skill removes it", JSON.parse(users.get("9000").skills).join() === "java,spring boot,microservices" && !JSON.stringify(calls).includes("✅ SQL"));
await post(cb(9000, "s:java")); await post(cb(9000, "s:spring boot")); await post(cb(9000, "s:microservices")); calls = []; await post(cb(9000, "s:_done"));
check("Done with zero skills is refused (not silently re-filled)", JSON.stringify(calls).includes("Select at least one skill") && JSON.parse(users.get("9000").skills).length === 0);
await post(cb(9000, "s:python")); await post(cb(9000, "s:_done")); await post(cb(9000, "e:3-4"));
check("finished with ONLY the chosen skill", JSON.parse(users.get("9000").skills).join() === "python" && users.get("9000").ready === 1);
// ---- fast taps: out-of-order delivery and simultaneous taps must not lose a toggle ----
await post(msg(9100, "/start", "Fast")); await post(cb(1000, "a:9100:30")); await post(msg(9100, "/start")); await post(cb(9100, "r:0")); await post(cb(9100, "m:skills"));
const tapId = (id, d) => post({ ...cb(9100, d), update_id: id });
await tapId(700001, "s:sql"); await tapId(700000, "s:microservices");          // Telegram delivered the older tap second
check("older update id arriving later is NOT dropped", !JSON.parse(users.get("9100").skills).includes("microservices") && !JSON.parse(users.get("9100").skills).includes("sql"));
await Promise.all([tapId(700010, "s:java"), tapId(700011, "s:spring boot")]);   // two taps at the same instant
check("simultaneous taps both apply", JSON.parse(users.get("9100").skills).length === 0);
// ---- a whole pasted profile (bullets, "Label:", brackets, versions) ----
await post(msg(9200, "/start", "Paste")); await post(cb(1000, "a:9200:30")); await post(msg(9200, "/start")); await post(cb(9200, "r:_own"));
await post(msg(9200, "Technical Competencies & Profile:\n\n  - Backend: Java (Core, Java 8+, 17, 21), Spring Boot 3, Spring Data JPA, Hibernate ORM, REST APIs, Microservices, Spring Security\n  - Messaging & Streaming: Apache Kafka, Azure Event Hub (Event-Driven Architecture, asynchronous processing)\n  - Cloud & DevOps: Azure (AKS, Application Gateway), Docker, CI/CD (Azure DevOps, GitHub Actions, Jenkins), Kong Konnect\n  - AI & Emerging Tech: Spring AI, LangChain4j, RAG pipelines, Vector Search (PGVector)\n  - Frontend & Databases: React.js, JavaScript, HTML5/CSS3, PostgreSQL, MySQL\n"));
{ const sk = JSON.parse(users.get("9200").skills);
  const must = ["java", "spring boot", "spring data jpa", "hibernate orm", "microservices", "spring security", "apache kafka", "azure event hub", "azure", "docker", "ci/cd", "azure devops", "github actions", "jenkins", "spring ai", "langchain4j", "pgvector", "react.js", "javascript", "html", "css", "postgresql", "mysql"];
  check("pasted profile -> clean skill list (no bullets/labels/versions)", must.every((m) => sk.includes(m)) && !sk.some((x) => /[:(]|^-|^\d+$|\)$/.test(x)));
  check("pasted profile keeps the first skills first", sk[0] === "java" && sk[1] === "spring boot"); }
// ---- reliable timer ----
ghCalls = []; await cron(); check("no GitHub token configured -> timer does nothing", ghCalls.length === 0);
env.GITHUB_TOKEN = "t0k"; env.GITHUB_REPO = "me/repo"; ghCalls = []; await cron();
check("timer starts the GitHub job when active users exist", ghCalls.length === 1 && ghCalls[0].url.endsWith("/repos/me/repo/actions/workflows/jobbot.yml/dispatches") && ghCalls[0].h.authorization === "Bearer t0k" && ghCalls[0].b.includes("main"));
for (const u of users.values()) u.paused = 1; ghCalls = []; await cron(); check("no active users -> no job started (saves minutes)", ghCalls.length === 0);
console.log(ok ? "ALL PASSED" : "SOME FAILED"); process.exit(ok ? 0 : 1);
