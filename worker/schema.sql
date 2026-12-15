CREATE TABLE IF NOT EXISTS users (
  chat      TEXT PRIMARY KEY,
  name      TEXT DEFAULT '',
  username  TEXT DEFAULT '',
  skills    TEXT DEFAULT '[]',
  exp_lo    INTEGER DEFAULT 0,
  exp_hi    INTEGER DEFAULT 40,
  locs      TEXT DEFAULT '[]',
  step      TEXT DEFAULT 'skills',
  ready     INTEGER DEFAULT 0,
  paused    INTEGER DEFAULT 0,
  sent      TEXT DEFAULT '[]',
  status    TEXT DEFAULT 'pending',   -- pending | approved | denied | expired | revoked | blocked
  expires   INTEGER DEFAULT 0,        -- ms epoch, 0 = never
  reminded  INTEGER DEFAULT 0,
  requested INTEGER DEFAULT 0,
  updated   INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
-- History of what each user searched for (one row per change); also run on an existing DB via migration_history.sql
CREATE TABLE IF NOT EXISTS search_history (
  id INTEGER PRIMARY KEY AUTOINCREMENT, chat TEXT, skills TEXT, exp_lo INTEGER, exp_hi INTEGER, locs TEXT, at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_history_chat ON search_history(chat, id);
