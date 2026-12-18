"""Small SQLite store: Messenger chats, leads already texted, CleanRound sign-in tokens."""
import json
import sqlite3
import time
from contextlib import closing

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages(psid TEXT, mid TEXT PRIMARY KEY, from_page INTEGER,
                                    text TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS leads(psid TEXT PRIMARY KEY, status TEXT, data TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
"""


def db():
    con = sqlite3.connect(config.DB_PATH)
    con.executescript(SCHEMA)
    return con


def add_message(psid, mid, from_page, text):
    with closing(db()) as con, con:
        con.execute("INSERT OR IGNORE INTO messages VALUES(?,?,?,?,?)",
                    (psid, mid, int(from_page), text or "", time.time()))


def chat(psid, limit=30):
    with closing(db()) as con:
        rows = con.execute("SELECT from_page,text FROM messages WHERE psid=? ORDER BY ts DESC LIMIT ?",
                           (psid, limit)).fetchall()
    return [("Jack" if p else "Customer", t) for p, t in reversed(rows)]


def last_customer_ts(psid):
    with closing(db()) as con:
        row = con.execute("SELECT MAX(ts) FROM messages WHERE psid=? AND from_page=0", (psid,)).fetchone()
    return row[0] if row and row[0] else 0


def jack_has_replied(psid) -> bool:
    """True if a human page reply exists (Page auto-replies are from_page=2, the bot's own 3)."""
    with closing(db()) as con:
        return con.execute("SELECT 1 FROM messages WHERE psid=? AND from_page=1", (psid,)).fetchone() is not None


def lead(psid):
    with closing(db()) as con:
        row = con.execute("SELECT status,data FROM leads WHERE psid=?", (psid,)).fetchone()
    return (row[0], json.loads(row[1])) if row else (None, None)


def set_lead(psid, status, data):
    with closing(db()) as con, con:
        con.execute("INSERT OR REPLACE INTO leads VALUES(?,?,?,?)",
                    (psid, status, json.dumps(data), time.time()))


def kv_get(k):
    with closing(db()) as con:
        row = con.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return row[0] if row else None


def kv_set(k, v):
    with closing(db()) as con, con:
        con.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (k, v))
