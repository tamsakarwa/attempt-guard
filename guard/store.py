"""Durable state of one shard: SQLite, one writer. The database itself refuses a wrong attempt."""
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS debits(
  id TEXT PRIMARY KEY, merchant TEXT NOT NULL, bank TEXT NOT NULL, amount INTEGER NOT NULL, template TEXT NOT NULL,
  cap INTEGER NOT NULL CHECK(cap BETWEEN 1 AND 4), deadline REAL NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('SCHEDULED','IN_FLIGHT','SUCCEEDED','EXHAUSTED','STOPPED','REVIEW','EXPIRED')),
  used INTEGER NOT NULL DEFAULT 0 CHECK(used <= cap), next_at REAL, stop INTEGER NOT NULL DEFAULT 0, probe_seen INTEGER NOT NULL DEFAULT 0
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS attempts(
  debit_id TEXT NOT NULL REFERENCES debits(id), n INTEGER NOT NULL CHECK(n BETWEEN 1 AND 4),
  state TEXT NOT NULL CHECK(state IN ('PENDING','SUCCESS','TECH','BUSINESS','STOP','REVIEW')),
  sent_at REAL NOT NULL, resent INTEGER NOT NULL DEFAULT 0,
  suspect INTEGER NOT NULL DEFAULT 0, checks INTEGER NOT NULL DEFAULT 0, check_at REAL, code TEXT,
  PRIMARY KEY(debit_id, n)
) WITHOUT ROWID;
-- never two unresolved attempts for one debit
CREATE UNIQUE INDEX IF NOT EXISTS one_open ON attempts(debit_id) WHERE state IN ('PENDING','REVIEW');
CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS incidents(at REAL, debit_id TEXT, what TEXT);
"""


def connect(path, durable=True, exclusive=False, wait=30):
    db = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=wait)
    try:
        return _setup(db, durable, exclusive)
    except sqlite3.Error:
        db.close()
        raise


def _setup(db, durable, exclusive):
    if exclusive:                                                           # a second worker on this shard cannot start
        db.execute('PRAGMA locking_mode=EXCLUSIVE')
    db.execute('PRAGMA journal_mode=WAL')
    db.execute(f"PRAGMA synchronous={'FULL' if durable else 'OFF'}")        # FULL: on disk before the debit is sent
    db.execute('PRAGMA foreign_keys=ON')
    db.executescript(SCHEMA)
    if exclusive:
        db.execute('BEGIN EXCLUSIVE')
        db.execute('COMMIT')
    return db
