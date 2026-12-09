-- One-time upgrade for a database created before access control existed.
ALTER TABLE users ADD COLUMN username TEXT DEFAULT '';
ALTER TABLE users ADD COLUMN status TEXT DEFAULT 'pending';
ALTER TABLE users ADD COLUMN expires INTEGER DEFAULT 0;
ALTER TABLE users ADD COLUMN reminded INTEGER DEFAULT 0;
ALTER TABLE users ADD COLUMN requested INTEGER DEFAULT 0;
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
UPDATE users SET status='approved', expires=0 WHERE status='pending' AND ready=1;
