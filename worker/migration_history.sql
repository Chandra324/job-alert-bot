-- History of what each user searched for (one row per change); also run on an existing DB via migration_history.sql
CREATE TABLE IF NOT EXISTS search_history (
  id INTEGER PRIMARY KEY AUTOINCREMENT, chat TEXT, skills TEXT, exp_lo INTEGER, exp_hi INTEGER, locs TEXT, at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_history_chat ON search_history(chat, id);
