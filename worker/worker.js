// Cloudflare Worker: private, admin-approved Telegram job bot.
//  - Buttons UI for skills / experience / location (instant replies)
//  - ACCESS CONTROL: only the owner (OWNER_CHAT_ID) is always allowed. Everyone else must be approved by the owner
//    for a chosen number of days; access expires automatically.
//  - Small authenticated API for the cloud job-fetcher.
// Secrets: TELEGRAM_BOT_TOKEN, WEBHOOK_SECRET, API_SECRET, OWNER_CHAT_ID.  D1 binding: DB.

const SKILLS = [
  ["Java", "java"], ["Spring Boot", "spring boot"], ["Microservices", "microservices"],
  ["Hibernate / JPA", "hibernate"], ["Kafka", "kafka"], ["REST APIs", "rest api"],
  ["React", "react"], ["Angular", "angular"], ["JavaScript", "javascript"],
  ["TypeScript", "typescript"], ["Node.js", "node"], ["Python", "python"],
  ["Django / Flask", "django"], ["Go", "golang"], [".NET / C#", "dotnet"],
  ["C++", "c++"], ["SQL", "sql"], ["PostgreSQL", "postgresql"],
  ["MySQL", "mysql"], ["MongoDB", "mongodb"], ["Redis", "redis"],
  ["AWS", "aws"], ["Azure", "azure"], ["GCP", "gcp"],
  ["Docker", "docker"], ["Kubernetes", "kubernetes"], ["CI/CD", "ci/cd"],
  ["DevOps", "devops"], ["Terraform", "terraform"], ["AI / ML", "machine learning"],
  ["GenAI / LLM", "genai"], ["Data Engineer", "data engineer"], ["Android", "android"],
  ["iOS", "ios"], ["QA / Automation", "automation"], ["Salesforce", "salesforce"],
];
const EXPS = ["0-1", "1-2", "2-3", "3-4", "4-5", "5-7", "7-10", "10-20"];
const LOCS = [
  ["India (all)", "india"], ["Remote", "remote"], ["Bangalore", "bangalore"], ["Hyderabad", "hyderabad"],
  ["Pune", "pune"], ["Chennai", "chennai"], ["Mumbai", "mumbai"], ["Delhi NCR", "delhi ncr"],
  ["Kochi", "kochi"], ["Ahmedabad", "ahmedabad"],
];
const ROLES = [
  ["☕ Java Backend", ["java", "spring boot", "microservices", "sql"]],
  ["⚛️ React / Frontend", ["react", "javascript", "typescript"]],
  ["🟢 Node.js / Full-stack", ["node", "javascript", "react", "sql"]],
  ["🐍 Python Developer", ["python", "django", "sql"]],
  ["📊 Data / Analytics", ["sql", "python", "data engineer"]],
  ["☁️ DevOps / Cloud", ["devops", "aws", "kubernetes", "docker", "ci/cd"]],
  ["🤖 AI / ML", ["machine learning", "python", "genai"]],
  ["📱 Mobile (Android / iOS)", ["android", "ios"]],
  ["🧪 QA / Testing", ["automation", "sql"]],
  ["💼 .NET Developer", ["dotnet", "sql", "azure"]],
];
const bar = (n) => "▰".repeat(n) + "▱".repeat(2 - n);
const SAMPLE = "📬 <b>This is what a job alert looks like</b> <i>(example)</i>\n\n<b>Java Developer</b>\n🏢 Example Company\n📍 Bangalore\n🧰 Matches: java, spring boot\n⏱ Experience: fits you | Posted 2h ago\n[ 🔗 Apply / View job ]\n\n👇 Use the menu at the bottom anytime. To change cities, tap <b>My settings → ✏️ Location</b>.";
const HELP = "<b>How this bot works</b>\n\n1️⃣ Tell me your role, experience and location (takes under a minute).\n2️⃣ I watch company career pages all day.\n3️⃣ When a <b>new, live</b> job matches you, I message you with an <b>Apply</b> button.\n\nUse the buttons at the bottom of the chat anytime: <b>My settings</b>, <b>Pause</b>, <b>Resume</b>.\nTo delete your data: /stop";
const BTN = { "📋 My settings": "/menu", "⏸ Pause alerts": "/pause", "▶️ Resume alerts": "/resume", "❓ Help": "/help", "👑 Admin": "/admin" };
const bottomKb = (isOwner) => ({ keyboard: [[{ text: "📋 My settings" }, { text: "⏸ Pause alerts" }], [{ text: "▶️ Resume alerts" }, { text: "❓ Help" }, ...(isOwner ? [{ text: "👑 Admin" }] : [])]], resize_keyboard: true, is_persistent: true });
const DAY = 86400000;
const MAX_PENDING = 50;          // cap on waiting requests (anti-flooding)
const REREQUEST_MS = DAY;        // a denied/expired user may re-request once a day
const DAY_CHOICES = [1, 3, 7, 14, 30, 90];

const esc = (s) => String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
const tg = (env, method, body) =>
  fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/${method}`, {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
  }).then((r) => r.json()).catch(() => ({ ok: false }));
const say = (env, chat, text, kb) => tg(env, "sendMessage", { chat_id: chat, text, parse_mode: "HTML", disable_web_page_preview: true, ...(kb ? { reply_markup: kb } : {}) });
const ownerId = (env) => String(env.OWNER_CHAT_ID || "");
const tellOwner = (env, text, kb) => (ownerId(env) ? say(env, ownerId(env), text, kb) : null);
const when = (ms) => new Date(ms).toLocaleDateString("en-IN", { timeZone: "Asia/Kolkata", day: "numeric", month: "short", year: "numeric" });
const daysLeft = (u) => (u.expires ? Math.max(0, Math.ceil((u.expires - Date.now()) / DAY)) : null);
const label = (u) => `${esc(u.name || "user")}${u.username ? " (@" + esc(u.username) + ")" : ""} <code>${esc(u.chat)}</code>`;

async function safeEqual(a, b) {
  const enc = new TextEncoder(), x = enc.encode(String(a || "")), y = enc.encode(String(b || ""));
  if (x.length !== y.length) return false;
  let diff = 0;                                   // constant-time comparison (no early exit)
  for (let i = 0; i < x.length; i++) diff |= x[i] ^ y[i];
  return diff === 0;
}

// ---------- storage ----------
async function getUser(env, chat) {
  const r = await env.DB.prepare("SELECT * FROM users WHERE chat=?").bind(chat).first();
  if (!r) return null;
  return { ...r, skills: JSON.parse(r.skills), locs: JSON.parse(r.locs) };
}
// Tap-to-toggle that cannot lose a tap: compare-and-swap on the stored list, retried if another tap changed it first.
async function toggleList(env, chat, col, val, max) {
  for (let i = 0; i < 6; i++) {
    const row = await env.DB.prepare(`SELECT ${col} FROM users WHERE chat=?`).bind(chat).first();
    if (!row) return null;
    const cur = JSON.parse(row[col]);
    const next = cur.includes(val) ? cur.filter((x) => x !== val) : [...cur, val].slice(0, max);
    const r = await env.DB.prepare(`UPDATE users SET ${col}=?, updated=? WHERE chat=? AND ${col}=?`).bind(JSON.stringify(next), Date.now(), chat, row[col]).run();
    if (((r && r.meta && r.meta.changes) ?? 1) > 0) return next;
  }
  return null;
}
// 'Spring Boot' / 'spring-boot' / 'springboot', 'microservice' / 'microservices' are one skill. Keeps the first one typed (order = priority).
const skillKey = (x) => String(x).toLowerCase().replace(/[^a-z0-9+#]/g, "").replace(/(?<=.{4})s$/, "");
const dedupeSkills = (list) => { const seen = new Set(); return list.filter((x) => { const k = skillKey(x); if (!k || seen.has(k)) return false; seen.add(k); return true; }); };
async function saveUser(env, u) {
  u.skills = dedupeSkills(u.skills);
  await env.DB.prepare(
    `INSERT INTO users(chat,name,username,skills,exp_lo,exp_hi,locs,step,ready,paused,sent,status,expires,reminded,requested,updated)
     VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
     ON CONFLICT(chat) DO UPDATE SET name=excluded.name,username=excluded.username,skills=excluded.skills,exp_lo=excluded.exp_lo,
     exp_hi=excluded.exp_hi,locs=excluded.locs,step=excluded.step,ready=excluded.ready,paused=excluded.paused,
     status=excluded.status,expires=excluded.expires,reminded=excluded.reminded,requested=excluded.requested,updated=excluded.updated`
  ).bind(u.chat, u.name || "", u.username || "", JSON.stringify(u.skills), u.exp_lo, u.exp_hi, JSON.stringify(u.locs),
    u.step, u.ready ? 1 : 0, u.paused ? 1 : 0, u.sent || "[]", u.status || "pending", u.expires || 0, u.reminded || 0, u.requested || 0, Date.now()).run();
  if (u.ready) await logSearch(env, u);
}
// Keep a history of what each user searches for (skills / experience / locations), one row per change. Best effort: never breaks the bot.
async function logSearch(env, u) {
  try {
    const snap = JSON.stringify([u.skills, u.exp_lo, u.exp_hi, u.locs]);
    const last = await env.DB.prepare("SELECT skills,exp_lo,exp_hi,locs FROM search_history WHERE chat=? ORDER BY id DESC LIMIT 1").bind(u.chat).first();
    if (last && JSON.stringify([JSON.parse(last.skills), last.exp_lo, last.exp_hi, JSON.parse(last.locs)]) === snap) return;
    await env.DB.prepare("INSERT INTO search_history(chat,skills,exp_lo,exp_hi,locs,at) VALUES(?,?,?,?,?,?)")
      .bind(u.chat, JSON.stringify(u.skills), u.exp_lo, u.exp_hi, JSON.stringify(u.locs), Date.now()).run();
  } catch (e) { /* table missing or DB hiccup: skip */ }
}
const newUser = (chat, from) => ({
  chat, name: ((from && from.first_name) || "").slice(0, 40), username: ((from && from.username) || "").slice(0, 40),
  skills: [], exp_lo: 0, exp_hi: 40, locs: [], step: "role", ready: 0, paused: 0, sent: "[]", status: "pending", expires: 0, reminded: 0, requested: 0,
});
const getMeta = async (env, k) => (await env.DB.prepare("SELECT v FROM meta WHERE k=?").bind(k).first())?.v ?? null;
const setMeta = (env, k, v) => env.DB.prepare("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v").bind(k, String(v)).run();
const delMeta = (env, k) => env.DB.prepare("DELETE FROM meta WHERE k=?").bind(k).run();

// ---------- job-profile keyboards / texts ----------
function roleKb() {
  const rows = []; let row = [];
  ROLES.forEach(([label2], i) => { row.push({ text: label2, callback_data: "r:" + i }); if (row.length === 2) { rows.push(row); row = []; } });
  if (row.length) rows.push(row);
  rows.push([{ text: "🛠 I'll pick my own skills", callback_data: "r:_own" }]);
  return { inline_keyboard: rows };
}
const roleText = () => `<b>Step 1 of 2</b>  ${bar(1)}\n\n<b>What kind of work do you do?</b>\nTap one - I'll pick the usual skills for it. You can change them later.`;
function skillsKb(u) {
  const rows = []; let row = [];
  for (const [label2, key] of SKILLS) {
    row.push({ text: (u.skills.includes(key) ? "✅ " : "") + label2, callback_data: "s:" + key });
    if (row.length === 3) { rows.push(row); row = []; }
  }
  if (row.length) rows.push(row);
  const known = new Set(SKILLS.map(([, k]) => k)); row = [];            // skills the user typed: shown as buttons too, so they can be removed
  for (const k of u.skills) {
    if (known.has(k) || new TextEncoder().encode("s:" + k).length > 64) continue;
    row.push({ text: "✅ " + k, callback_data: "s:" + k }); if (row.length === 2) { rows.push(row); row = []; }
  }
  if (row.length) rows.push(row);
  rows.push([{ text: "✍️ Type my own", callback_data: "s:_type" }, { text: "🎯 Quick roles", callback_data: "b:role" }]);
  rows.push([{ text: "Done ➡️", callback_data: "s:_done" }]);
  return { inline_keyboard: rows };
}
const skillsText = (u) => `<b>Your skills</b>\nTap to add or remove. Then press <b>Done</b>.\n\n<b>Selected:</b> ${u.skills.length ? esc(u.skills.join(", ")) : "none yet"}`;
function expKb(u) {
  const cur = `${u.exp_lo}-${u.exp_hi}`; const rows = []; let row = [];
  for (const e of EXPS) { row.push({ text: (cur === e ? "✅ " : "") + e + " yrs", callback_data: "e:" + e }); if (row.length === 4) { rows.push(row); row = []; } }
  rows.push([{ text: "✍️ Type my own", callback_data: "e:_type" }]);
  rows.push([{ text: "⬅ Back", callback_data: u.ready ? "b:menu" : "b:role" }, { text: "✏️ Change skills", callback_data: "m:skills" }]);
  return { inline_keyboard: rows };
}
const expText = (u) => `<b>Step 2 of 2</b>  ${bar(2)}\n\n<b>How many years of experience do you have?</b>\nOne tap and you're done - I'll only show jobs that fit.\n\n🧰 Your skills: ${esc(u.skills.join(", ") || "-")}`;
function locKb(u) {
  const rows = []; let row = [];
  for (const [label2, key] of LOCS) { row.push({ text: (u.locs.includes(key) ? "✅ " : "") + label2, callback_data: "l:" + key }); if (row.length === 2) { rows.push(row); row = []; } }
  if (row.length) rows.push(row);
  rows.push([{ text: "✍️ Type my own", callback_data: "l:_type" }]);
  rows.push([{ text: "⬅ Back", callback_data: "b:menu" }, { text: "Save ✔️", callback_data: "l:_done" }]);
  return { inline_keyboard: rows };
}
const locText = (u) => `<b>Where do you want to work?</b>\nTap one or more. <i>Remote</i> = remote jobs open to India or worldwide.\n\n📍 Selected: ${u.locs.length ? esc(u.locs.join(", ")) : "none yet"}`;
const summaryText = (u, isOwner) =>
  `<b>${u.paused ? "⏸ Alerts are paused" : "🎉 You're all set - alerts are ON"}</b>\n\n<b>Skills:</b> ${esc(u.skills.join(", "))}\n<b>Experience:</b> ${u.exp_lo}-${u.exp_hi} years\n<b>Locations:</b> ${esc(u.locs.join(", "))}\n` +
  (!isOwner && u.expires ? `<b>Access until:</b> ${when(u.expires)} (${daysLeft(u)} day${daysLeft(u) === 1 ? "" : "s"} left)\n` : "") +
  `\n🔔 I check company career pages all day and message you only when a <b>new, live job</b> matches. Your first jobs arrive within ~30 minutes.` +
  (isOwner ? "\n\n👑 Admin: /admin to manage who has access." : "");
const menuKb = (u) => ({
  inline_keyboard: [
    [{ text: "✏️ Skills", callback_data: "m:skills" }, { text: "✏️ Experience", callback_data: "m:exp" }, { text: "✏️ Location", callback_data: "m:loc" }],
    [{ text: u.paused ? "▶️ Resume alerts" : "⏸ Pause alerts", callback_data: u.paused ? "m:resume" : "m:pause" }],
    [{ text: "🗑 Delete my data", callback_data: "x:ask" }],
  ],
});
async function show(env, u, chat, msgId, kind) {
  const map = { role: [roleText(), roleKb()], skills: [skillsText(u), skillsKb(u)], exp: [expText(u), expKb(u)], loc: [locText(u), locKb(u)], menu: [summaryText(u, chat === ownerId(env)), menuKb(u)] };
  const [text, kb] = map[kind];
  const body = { chat_id: chat, text, parse_mode: "HTML", reply_markup: kb, disable_web_page_preview: true };
  return msgId ? tg(env, "editMessageText", { ...body, message_id: msgId }) : tg(env, "sendMessage", body);
}

// ---------- parsing ----------
const parseList = (s, max = 15) => [...new Set(String(s).split(/[,\n;]/).map((x) => x.trim().toLowerCase().slice(0, 40)).filter(Boolean))].slice(0, max);
// Skills typed by hand. With commas/new lines each part is one skill. Without any separator ("java spring boot kafka") split into
// known multi-word skills first, otherwise single words - so one long phrase never becomes one skill that matches nothing.
const PHRASES = ["spring boot", "spring data", "spring security", "rest api", "rest apis", "machine learning", "deep learning", "data engineer", "data science", "data analyst",
  "sap cpi", "sap abap", "sap fico", "sap hana", "sap pi/po", "apache spark", "apache kafka", "power bi", "react native", "node js", "elastic search", "big data",
  "unit testing", "system design", "ci/cd", "spring cloud", "web services", "full stack", "core java", "azure devops", "aws lambda"];
// A pasted profile ("- Backend: Java (Core, Java 8+), Spring Boot 3, ..."): drop bullets and "Label:" prefixes, keep what is inside brackets as
// skills of their own, drop bare version numbers ("17", "Java 8+", "Spring Boot 3" -> "spring boot"), split "HTML5/CSS3" but keep "ci/cd".
const NOT_SKILLS = new Set(["core", "basics", "basic", "fundamentals", "etc", "and more", "others", "tools", "skills"]);
const KEEP_SLASH = new Set(["ci/cd", "pi/po", "ui/ux", "tcp/ip", "i/o", "ml/ai", "ai/ml", "pl/sql", "a/b"]);
function normSkill(x) {
  x = x.toLowerCase().replace(/[()\[\]{}"'`*]/g, " ").replace(/\s+/g, " ").trim().replace(/[.:;]+$/, "").trim();
  x = x.replace(/\s+(v|version\s*)?\d+(\.\d+)*\+?$/, "").replace(/^(html|css)\d+$/, "$1").trim();      // trailing version only
  if (!/[a-z]/.test(x) || x.length < 2 || NOT_SKILLS.has(x) || x.split(" ").length > 5) return "";
  return x.slice(0, 40);
}
function parsePasted(text, max) {
  const out = [];
  const add = (raw) => {
    const t = String(raw).toLowerCase();
    const parts = !KEEP_SLASH.has(t.trim()) && /^[a-z0-9+#.]{3,}\/[a-z0-9+#.]{3,}$/.test(t.trim()) ? t.trim().split("/") : [t];
    for (const q of parts) { const n = normSkill(q); if (n) out.push(n); }
  };
  for (let line of String(text).split(/\n/)) {
    line = line.replace(/^\s*([-\u2022*\u2013\u00b7>]|\d+[.)])\s*/, "").trim();
    if (!line) continue;
    const m = line.match(/^([^:(),]{1,45}):\s*(.*)$/);                   // "Backend: ..." -> keep what follows; "Header:" alone is dropped
    if (m) line = m[2];
    if (!line) continue;
    let depth = 0, cur = "", items = [];
    for (const ch of line) {
      if (ch === "(" || ch === "[") depth++; if (ch === ")" || ch === "]") depth = Math.max(0, depth - 1);
      if ((ch === "," || ch === ";") && depth === 0) { items.push(cur); cur = ""; } else cur += ch;
    }
    items.push(cur);
    for (const it of items) {
      const b = it.match(/^([^(\[]*)[(\[](.*)[)\]]\s*(.*)$/);
      if (b) { add(b[1] + " " + b[3]); for (const inner of b[2].split(/[,;]/)) add(inner); } else add(it);
    }
  }
  return [...new Set(out)].slice(0, max);
}
function parseSkills(text, max = 40) {
  const t = String(text).toLowerCase();
  if (/[(\[:\n]/.test(t)) return parsePasted(t, max);
  if (/[,;]/.test(t)) return parseList(t, max);
  const words = t.replace(/\b(and|with|using|&)\b/g, " ").split(/\s+/).filter((w) => w && w !== "&");
  if (words.length < 3) return parseList(t, max);                        // 'spring boot', 'sap cpi' stay one skill
  const out = [];
  for (let i = 0; i < words.length;) {
    let took = 0;
    for (const n of [3, 2]) { const ph = words.slice(i, i + n).join(" "); if (n <= words.length - i && PHRASES.includes(ph)) { out.push(ph); took = n; break; } }
    if (!took) { out.push(words[i]); took = 1; }
    i += took;
  }
  return [...new Set(out.map((x) => x.slice(0, 40)))].slice(0, max);
}
function parseExp(s) {
  const m = String(s).trim().match(/^(\d{1,2})(?:\s*(?:-|–|to)\s*(\d{1,2}))?\s*(?:years|yrs|year|y)?$/i);
  if (!m) return null;
  const a = +m[1], b = m[2] ? +m[2] : a;
  return b > 40 ? null : [Math.min(a, b), Math.max(a, b)];
}
async function completeSetup(env, u, chat, msgId) {      // 2-tap setup: location defaults to India + Remote
  if (!u.locs.length) u.locs = ["india", "remote"];
  u.ready = 1; u.step = "done"; u.paused = 0; await saveUser(env, u);
  await show(env, u, chat, msgId, "menu");
  return say(env, chat, SAMPLE, bottomKb(chat === ownerId(env)));
}
function finishEdit(u, nextStep) { if (u.ready) { u.step = "done"; return "menu"; } u.step = nextStep; return nextStep; }

// ---------- ACCESS CONTROL ----------
const durKb = (id, extra) => ({
  inline_keyboard: [
    DAY_CHOICES.slice(0, 3).map((d) => ({ text: `${d} day${d > 1 ? "s" : ""}`, callback_data: `a:${id}:${d}` })),
    DAY_CHOICES.slice(3).map((d) => ({ text: `${d} days`, callback_data: `a:${id}:${d}` })),
    [{ text: "✍️ Custom days", callback_data: `a:${id}:c` }, ...(extra ? [] : [{ text: "❌ Deny", callback_data: `a:${id}:d` }, { text: "🚫 Block", callback_data: `a:${id}:b` }])],
  ],
});
async function notifyOwnerRequest(env, u) {
  return tellOwner(env, `🔔 <b>New access request</b>\n${label(u)}\n\nHow many days should they have access?`, durKb(u.chat));
}
async function approve(env, id, days) {
  let u = await getUser(env, id);
  if (!u) return null;
  u.status = "approved"; u.expires = Date.now() + days * DAY; u.reminded = 0; u.paused = 0;
  if (!u.ready) u.step = "skills";
  await saveUser(env, u);
  await say(env, id, `✅ <b>Access approved for ${days} day${days > 1 ? "s" : ""}</b> (until ${when(u.expires)}).\n\nSend /start to set up your skills, experience and location.`);
  return u;
}
async function setStatus(env, id, status, userMsg) {
  const u = await getUser(env, id);
  if (!u) return null;
  u.status = status; u.paused = 1; await saveUser(env, u);
  if (userMsg) await say(env, id, userMsg);
  return u;
}

// Returns true if this (non-owner) user may use the bot; otherwise replies appropriately and returns false.
async function gate(env, u, cmd) {
  const now = Date.now();
  if (u.status === "blocked") return false;                                    // silent
  if (u.status === "approved") {
    if (u.expires && u.expires <= now) {
      u.status = "expired"; u.paused = 1; await saveUser(env, u);
      await say(env, u.chat, "⏰ Your access has ended. Send /start to request it again.");
      await tellOwner(env, `⏰ Access expired: ${label(u)}`);
      return false;
    }
    return true;
  }
  const canRequest = !u.requested || (u.status !== "pending" && cmd === "/start" && now - u.requested > REREQUEST_MS);
  if (canRequest) {
    const { n } = (await env.DB.prepare("SELECT COUNT(*) AS n FROM users WHERE status='pending'").first()) || { n: 0 };
    if (n >= MAX_PENDING) { await say(env, u.chat, "Too many pending requests right now. Please try again later."); return false; }
    u.status = "pending"; u.requested = now; await saveUser(env, u);
    await say(env, u.chat, "🔒 <b>This bot is private.</b>\nI've sent your access request to the admin. You'll get a message here as soon as it's approved.");
    await notifyOwnerRequest(env, u);
    return false;
  }
  if (u.status === "pending") await say(env, u.chat, "⏳ Your request is waiting for the admin's approval. You'll be notified here.");
  else await say(env, u.chat, "🔒 You don't have access right now. Send /start to request it again (once per day).");
  return false;
}

// ---------- owner / admin ----------
async function sendUserList(env, chat) {
  const { results } = await env.DB.prepare("SELECT * FROM users ORDER BY updated DESC LIMIT 20").all();
  const others = (results || []).filter((r) => r.chat !== ownerId(env));
  if (!others.length) return say(env, chat, "👑 <b>Admin</b>\nNo other users yet. When someone messages the bot, you'll get an approval request here.");
  const icon = { approved: "✅", pending: "⏳", denied: "❌", expired: "⌛", revoked: "⛔", blocked: "🚫" };
  const lines = others.map((r) => {
    const left = r.status === "approved" && r.expires ? ` - ${Math.max(0, Math.ceil((r.expires - Date.now()) / DAY))}d left` : "";
    return `${icon[r.status] || "•"} ${esc(r.name || "user")}${r.username ? " @" + esc(r.username) : ""} <code>${esc(r.chat)}</code> - ${r.status}${left}`;
  });
  const rows = others.map((r) => [{ text: `⏱ Grant / extend: ${(r.name || r.chat).slice(0, 14)}`, callback_data: `u:e:${r.chat}` }, { text: "⛔ Revoke", callback_data: `u:r:${r.chat}` }]);
  return say(env, chat, `👑 <b>Admin - users</b>\n\n${lines.join("\n")}\n\nTap a button to grant days or revoke access.`, { inline_keyboard: rows });
}
async function ownerText(env, chat, cmd, arg, text) {
  if (cmd === "/admin" || cmd === "/users" || cmd === "/pending") { await sendUserList(env, chat); return true; }
  if (cmd === "/grant" || cmd === "/revoke" || cmd === "/block") {
    const [id, d] = arg.split(/\s+/);
    if (!/^\d{3,20}$/.test(id || "") || id === ownerId(env)) { await say(env, chat, "Usage: /grant &lt;chat_id&gt; &lt;days&gt;, /revoke &lt;chat_id&gt;, /block &lt;chat_id&gt;"); return true; }
    if (cmd === "/grant") {
      const days = parseInt(d, 10);
      if (!(days >= 1 && days <= 365)) { await say(env, chat, "Days must be 1-365."); return true; }
      const u = await approve(env, id, days);
      await say(env, chat, u ? `✅ Granted ${days} days to ${label(u)}` : "No such user (they must message the bot first).");
    } else {
      const u = await setStatus(env, id, cmd === "/block" ? "blocked" : "revoked", cmd === "/revoke" ? "⛔ Your access has been ended by the admin." : null);
      await say(env, chat, u ? `${cmd === "/block" ? "🚫 Blocked" : "⛔ Revoked"}: ${label(u)}` : "No such user.");
    }
    return true;
  }
  if (/^\d{1,3}$/.test(text)) {                       // reply to "Custom days"
    const target = await getMeta(env, "await_days");
    if (target) {
      const days = parseInt(text, 10);
      if (days < 1 || days > 365) { await say(env, chat, "Please type a number of days from 1 to 365."); return true; }
      await delMeta(env, "await_days");
      const u = await approve(env, target, days);
      await say(env, chat, u ? `✅ Approved ${label(u)} for ${days} day${days > 1 ? "s" : ""} (until ${when(u.expires)}).` : "That user no longer exists.");
      return true;
    }
  }
  return false;
}
async function ownerCallback(env, q, data) {
  const chat = ownerId(env), msgId = q.message.message_id;
  const ack = (t) => tg(env, "answerCallbackQuery", { callback_query_id: q.id, text: t });
  const edit = (text, kb) => tg(env, "editMessageText", { chat_id: chat, message_id: msgId, text, parse_mode: "HTML", ...(kb ? { reply_markup: kb } : {}) });
  const [k, a, b] = data.split(":");
  if (k === "a") {                                                       // a:<chat>:<days|c|d|b>
    const id = a;
    if (!/^\d{3,20}$/.test(id) || id === chat) return ack("Invalid");
    if (b === "c") { await setMeta(env, "await_days", id); await ack(); return say(env, chat, "✍️ Type the number of days (1-365) for this user."); }
    if (b === "d") { const u = await setStatus(env, id, "denied", "❌ Your access request was not approved."); await ack("Denied"); return edit(`❌ Denied: ${u ? label(u) : esc(id)}`); }
    if (b === "b") { const u = await setStatus(env, id, "blocked", null); await ack("Blocked"); return edit(`🚫 Blocked: ${u ? label(u) : esc(id)}`); }
    const days = parseInt(b, 10);
    if (!DAY_CHOICES.includes(days)) return ack("Invalid");
    const u = await approve(env, id, days);
    await ack("Approved");
    return edit(u ? `✅ Approved ${label(u)} for ${days} day${days > 1 ? "s" : ""} (until ${when(u.expires)}).` : "That user no longer exists.");
  }
  if (k === "u") {                                                       // u:e:<chat> | u:r:<chat>
    if (!/^\d{3,20}$/.test(b || "")) return ack("Invalid");
    if (a === "e") { await ack(); return say(env, chat, `Grant / extend access for <code>${esc(b)}</code> - from today, for how long?`, durKb(b, true)); }
    if (a === "r") { const u = await setStatus(env, b, "revoked", "⛔ Your access has been ended by the admin."); await ack("Revoked"); return say(env, chat, u ? `⛔ Revoked: ${label(u)}` : "No such user."); }
  }
  return ack();
}

// ---------- Telegram updates ----------
async function onMessage(env, m) {
  if (!m.chat || m.chat.type !== "private" || typeof m.text !== "string" || !m.from) return;
  const chat = String(m.chat.id), raw = m.text.trim().slice(0, 3000), text = BTN[raw] || raw;
  const isOwner = chat === ownerId(env);
  const [cmdRaw, ...rest] = text.split(/\s+/);
  const cmd = cmdRaw.startsWith("/") ? cmdRaw.split("@")[0].toLowerCase() : "";
  const arg = rest.join(" ");

  if (isOwner && (await ownerText(env, chat, cmd, arg, text))) return;
  let u = await getUser(env, chat);
  if (cmd === "/stop") {
    if (!u) return;
    return say(env, chat, "Delete all your data and stop alerts?", { inline_keyboard: [[{ text: "Yes, delete", callback_data: "x:yes" }, { text: "Cancel", callback_data: "x:no" }]] });
  }
  if (!u) u = newUser(chat, m.from);
  if (isOwner) { u.status = "approved"; u.expires = 0; }
  else if (!(await gate(env, u, cmd))) return;

  if (cmd === "/help") { await saveUser(env, u); return say(env, chat, HELP, u.ready ? bottomKb(isOwner) : null); }
  if (cmd === "/start" || cmd === "/menu" || cmd === "/status") {
    if (u.ready) { await saveUser(env, u); await say(env, chat, "👇 Use the buttons at the bottom anytime.", bottomKb(isOwner)); return show(env, u, chat, null, "menu"); }
    u.step = "role"; await saveUser(env, u);
    await say(env, chat, "👋 <b>Welcome!</b>\nI'll send you <b>new, live job openings</b> that match you - straight from company career pages.\n\nSetup takes under a minute.");
    return show(env, u, chat, null, "role");
  }
  if (cmd === "/skills" && arg) { u.skills = parseSkills(arg); u.step = u.ready ? "done" : "exp"; await saveUser(env, u); return show(env, u, chat, null, u.ready ? "menu" : "exp"); }
  if (cmd === "/exp" && arg) { const r = parseExp(arg); if (!r) return say(env, chat, "Example: /exp 3-4"); [u.exp_lo, u.exp_hi] = r; await saveUser(env, u); return u.ready ? show(env, u, chat, null, "menu") : u.skills.length ? completeSetup(env, u, chat, null) : show(env, u, chat, null, "role"); }
  if ((cmd === "/location" || cmd === "/locations") && arg) { u.locs = parseList(arg, 10); u.ready = u.skills.length ? 1 : 0; u.step = u.ready ? "done" : "skills"; await saveUser(env, u); return show(env, u, chat, null, u.ready ? "menu" : "skills"); }
  if (cmd === "/pause") { u.paused = 1; await saveUser(env, u); return show(env, u, chat, null, "menu"); }
  if (cmd === "/resume") { u.paused = 0; await saveUser(env, u); return show(env, u, chat, null, "menu"); }

  if (u.step === "await_skills") { u.skills = [...new Set([...u.skills, ...parseSkills(text)])].slice(0, 40); u.step = "skills"; await saveUser(env, u); return show(env, u, chat, null, "skills"); }
  if (u.step === "await_exp") {
    const r = parseExp(text); if (!r) return say(env, chat, "Please type like <b>3-4</b> or <b>2</b>.");
    [u.exp_lo, u.exp_hi] = r;
    if (u.ready) { u.step = "done"; await saveUser(env, u); return show(env, u, chat, null, "menu"); }
    return completeSetup(env, u, chat, null);
  }
  if (u.step === "await_loc") { u.locs = [...new Set([...u.locs, ...parseList(text, 10)])].slice(0, 12); u.step = "loc"; await saveUser(env, u); return show(env, u, chat, null, "loc"); }
  if ((u.step === "skills" || (u.step === "role" && !u.ready)) && text && !cmd) {   // plain text on the skills (or first) screen = skills they typed
    u.skills = [...new Set([...u.skills, ...parseSkills(text)])].slice(0, 40); u.step = "skills"; await saveUser(env, u); return show(env, u, chat, null, "skills");
  }
  await saveUser(env, u);
  if (u.ready) return show(env, u, chat, null, "menu");
  return show(env, u, chat, null, ["exp", "loc", "skills"].includes(u.step) ? u.step : "role");
}

async function onCallback(env, q) {
  const chat = String(q.message.chat.id), msgId = q.message.message_id, data = String(q.data || "").slice(0, 64);
  if (q.message.chat.type !== "private" || String(q.from.id) !== chat) return;
  const isOwner = chat === ownerId(env);
  const ack = (text, alert) => tg(env, "answerCallbackQuery", { callback_query_id: q.id, text, show_alert: !!alert });
  const kind = data.slice(0, 1), val = data.slice(2);

  if (kind === "a" || kind === "u") {                                   // admin-only actions
    if (!isOwner) return ack("Not allowed", true);
    return ownerCallback(env, q, data);
  }
  let u = await getUser(env, chat);
  if (!u) { if (kind === "x") return ack(); u = newUser(chat, q.from); }
  if (isOwner) { u.status = "approved"; u.expires = 0; }
  else {                                                                // approved + not expired, otherwise no access
    const ok = u.status === "approved" && (!u.expires || u.expires > Date.now());
    if (!ok) return ack("Access is not active. Send /start to request it.", true);
  }

  if (kind === "r") {
    if (val === "_own") {                                  // show the grid AND ask them to type, so typed skills are actually captured
      u.step = "await_skills"; await saveUser(env, u); await ack(); await show(env, u, chat, msgId, "skills");
      return say(env, chat, "✍️ Type your skills separated by commas, e.g. <i>kafka, elasticsearch, spark</i>\n<i>List your strongest skill first - it counts most when matching jobs.</i>");
    }
    const role = ROLES[parseInt(val, 10)]; if (!role) return ack();
    u.skills = [...role[1]]; const k = finishEdit(u, "exp"); await saveUser(env, u); await ack(role[0]); return show(env, u, chat, msgId, k);
  }
  if (kind === "b") {
    const to2 = { role: "role", exp: "exp", skills: "skills", menu: "menu" }[val]; if (!to2) return ack();
    u.step = to2 === "menu" ? "done" : to2; await saveUser(env, u); await ack(); return show(env, u, chat, msgId, to2);
  }
  if (kind === "s") {
    if (val === "_done") { if (!u.skills.length) return ack("Select at least one skill first", true); const k = finishEdit(u, "exp"); await saveUser(env, u); await ack(); return show(env, u, chat, msgId, k); }
    if (val === "_type") { u.step = "await_skills"; await saveUser(env, u); await ack(); return say(env, chat, "✍️ Type your skills separated by commas, e.g. <i>kafka, elasticsearch, spark</i>"); }
    const next = await toggleList(env, chat, "skills", val, 40);
    if (next) u.skills = next; else { u.skills = u.skills.includes(val) ? u.skills.filter((x) => x !== val) : [...u.skills, val].slice(0, 40); await saveUser(env, u); }
    await ack(); return show(env, u, chat, msgId, "skills");
  }
  if (kind === "e") {
    if (val === "_type") { u.step = "await_exp"; await saveUser(env, u); await ack(); return say(env, chat, "✍️ Type your experience in years, e.g. <b>3-4</b> or <b>2</b>"); }
    const r = parseExp(val); if (!r) return ack("Invalid range", true);
    [u.exp_lo, u.exp_hi] = r; await ack();
    if (u.ready) { u.step = "done"; await saveUser(env, u); return show(env, u, chat, msgId, "menu"); }
    return completeSetup(env, u, chat, msgId);
  }
  if (kind === "l") {
    if (val === "_done") { if (!u.locs.length) return ack("Select at least one location", true); u.ready = 1; u.step = "done"; u.paused = 0; await saveUser(env, u); await ack("Alerts are ON ✅"); await show(env, u, chat, msgId, "menu"); return say(env, chat, "👇 Use the buttons at the bottom anytime: settings, pause, resume.", bottomKb(isOwner)); }
    if (val === "_type") { u.step = "await_loc"; await saveUser(env, u); await ack(); return say(env, chat, "✍️ Type locations separated by commas, e.g. <i>coimbatore, noida</i>"); }
    const next = await toggleList(env, chat, "locs", val, 12);
    if (next) u.locs = next; else { u.locs = u.locs.includes(val) ? u.locs.filter((x) => x !== val) : [...u.locs, val]; await saveUser(env, u); }
    await ack(); return show(env, u, chat, msgId, "loc");
  }
  if (kind === "m") {
    if (val === "pause" || val === "resume") { u.paused = val === "pause" ? 1 : 0; await saveUser(env, u); await ack(); return show(env, u, chat, msgId, "menu"); }
    if (["skills", "exp", "loc"].includes(val)) { u.step = val; await saveUser(env, u); await ack(); return show(env, u, chat, msgId, val); }
  }
  if (kind === "x") {
    if (val === "ask") { await ack(); return say(env, chat, "Delete all your data and stop alerts?", { inline_keyboard: [[{ text: "Yes, delete", callback_data: "x:yes" }, { text: "Cancel", callback_data: "x:no" }]] }); }
    if (val === "yes") {
      if (isOwner) { await ack("Owner data kept"); return tg(env, "editMessageText", { chat_id: chat, message_id: msgId, text: "As the admin your account stays. Use /pause to stop alerts." }); }
      await env.DB.prepare("DELETE FROM users WHERE chat=? AND status='approved'").bind(chat).run();
      try { await env.DB.prepare("DELETE FROM search_history WHERE chat=?").bind(chat).run(); } catch (e) { /* no history table yet */ }   // only approved users can self-delete (blocked/denied rows stay so the block holds)
      await ack("Deleted"); return tg(env, "editMessageText", { chat_id: chat, message_id: msgId, text: "Your data is deleted and alerts are off." });
    }
    if (val === "no") { await ack(); return tg(env, "editMessageText", { chat_id: chat, message_id: msgId, text: "Cancelled. Nothing was deleted." }); }
  }
  return ack();
}

// ---------- scheduled: expire access + 1-day reminders ----------
async function runExpiry(env) {
  const now = Date.now();
  const exp = await env.DB.prepare("SELECT * FROM users WHERE status='approved' AND expires>0 AND expires<=?").bind(now).all();
  for (const r of exp.results || []) {
    await env.DB.prepare("UPDATE users SET status='expired', paused=1 WHERE chat=?").bind(r.chat).run();
    await say(env, r.chat, "⏰ Your access has ended. Send /start to request it again.");
    await tellOwner(env, `⏰ Access expired: ${label(r)}`, durKb(r.chat, true));
  }
  const soon = await env.DB.prepare("SELECT * FROM users WHERE status='approved' AND expires>? AND expires<=? AND reminded=0").bind(now, now + DAY).all();
  for (const r of soon.results || []) {
    await env.DB.prepare("UPDATE users SET reminded=1 WHERE chat=?").bind(r.chat).run();
    await say(env, r.chat, `⏳ Your access ends on ${when(r.expires)} (in under a day).`);
    await tellOwner(env, `⏳ Access ending within 24h: ${label(r)}\nExtend?`, durKb(r.chat, true));
  }
}

// ---------- reliable timer: start the GitHub job (GitHub's own cron is unreliable) ----------
async function kickJobs(env) {
  if (!env.GITHUB_TOKEN || !env.GITHUB_REPO) return;
  const row = await env.DB.prepare("SELECT COUNT(*) AS n FROM users WHERE ready=1 AND paused=0 AND status='approved' AND (expires=0 OR expires>?)").bind(Date.now()).first();
  if (!row || !row.n) return;                                   // nobody to alert -> save Actions minutes
  const r = await fetch(`https://api.github.com/repos/${env.GITHUB_REPO}/actions/workflows/jobbot.yml/dispatches`, {
    method: "POST",
    headers: { authorization: `Bearer ${env.GITHUB_TOKEN}`, accept: "application/vnd.github+json", "user-agent": "job-alert-worker", "x-github-api-version": "2022-11-28", "content-type": "application/json" },
    body: JSON.stringify({ ref: "main" }),
  });
  if (!r.ok) console.log("job dispatch failed", r.status);
}

// ---------- HTTP ----------
export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    if (url.pathname === "/webhook" && req.method === "POST") {
      if (!(await safeEqual(req.headers.get("x-telegram-bot-api-secret-token"), env.WEBHOOK_SECRET))) return new Response("forbidden", { status: 403 });
      if (Number(req.headers.get("content-length") || 0) > 100000) return new Response("too large", { status: 413 });
      let upd; try { upd = await req.json(); } catch { return new Response("ok"); }
      try {
        if (typeof upd.update_id === "number") {             // drop only true duplicates; Telegram may deliver quick taps out of order
          let recent = []; try { recent = JSON.parse((await getMeta(env, "recent_updates")) || "[]"); } catch { recent = []; }
          if (recent.includes(upd.update_id)) return new Response("ok");
          await setMeta(env, "recent_updates", JSON.stringify([...recent, upd.update_id].slice(-200)));
        }
        if (upd.message) await onMessage(env, upd.message);
        else if (upd.callback_query && upd.callback_query.message) await onCallback(env, upd.callback_query);
      } catch (e) { console.log("handler error", String(e).slice(0, 200)); }
      return new Response("ok");
    }
    if (url.pathname.startsWith("/api/")) {
      if (!(await safeEqual(req.headers.get("authorization"), `Bearer ${env.API_SECRET}`))) return new Response("forbidden", { status: 403 });
      if (url.pathname === "/api/users" && req.method === "GET") {
        const { results } = await env.DB.prepare("SELECT chat,skills,exp_lo,exp_hi,locs,sent FROM users WHERE ready=1 AND paused=0 AND status='approved' AND (expires=0 OR expires>?)").bind(Date.now()).all();
        return Response.json(results.map((r) => ({ chat: r.chat, owner: String(r.chat) === String(env.OWNER_CHAT_ID), skills: JSON.parse(r.skills), exp: [r.exp_lo, r.exp_hi], locs: JSON.parse(r.locs), sent: JSON.parse(r.sent) })));
      }
      if (url.pathname === "/api/history" && req.method === "GET") {
        const { results } = await env.DB.prepare("SELECT chat,skills,exp_lo,exp_hi,locs,at FROM search_history ORDER BY id DESC LIMIT 1000").all();
        return Response.json(results.map((r) => ({ chat: r.chat, skills: JSON.parse(r.skills), exp: [r.exp_lo, r.exp_hi], locs: JSON.parse(r.locs), at: r.at })));
      }
      if (url.pathname === "/api/sent" && req.method === "POST") {
        const body = await req.json(); const stmts = [];
        for (const up of body.updates || []) {
          const row = await env.DB.prepare("SELECT sent FROM users WHERE chat=?").bind(up.chat).first();
          if (!row) continue;
          stmts.push(env.DB.prepare("UPDATE users SET sent=? WHERE chat=?").bind(JSON.stringify([...JSON.parse(row.sent), ...up.add].slice(-3000)), up.chat));
        }
        for (const c of body.blocked || []) stmts.push(env.DB.prepare("UPDATE users SET paused=1 WHERE chat=?").bind(c));
        if (stmts.length) await env.DB.batch(stmts);
        return Response.json({ ok: true });
      }
    }
    return new Response("Job Alert Bot is running.");
  },
  async scheduled(event, env, ctx) { ctx.waitUntil(Promise.all([runExpiry(env), kickJobs(env)])); },
};
