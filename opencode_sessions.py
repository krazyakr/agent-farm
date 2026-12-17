"""Collect OpenCode sessions from the SQLite database OpenCode already writes.

OpenCode 2.x keeps every session, message and tool call in one SQLite database under the
XDG data folder — the same root on every platform. This module opens it strictly read-only
with the standard library's sqlite3, derives each session's state from its newest messages,
and maps child sessions (parent_id) to the subagents under their head. Nothing is hooked,
no OpenCode process is asked or started, and nothing is ever written: a database that is
missing, unreadable or older than 2.x simply yields no sessions.
"""
from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import time
from urllib.parse import quote

from apppaths import opencode_db
from collector import Agent, Instance, clean_text
from helpers import Debounce

log = logging.getLogger("agent_farm.opencode")

QUIET_KEEP_S = 24 * 3600       # a session is listed this long after its last recorded activity
BUSY_TTL_S = 15 * 60           # busy evidence older than this: the service may have died mid-turn
WAITING_TTL_S = 30 * 60        # a question may sit waiting longer than a tool may run
QUESTION_TOOL = "question"     # OpenCode's ask-the-user tool: a running one means the session waits
RECENT_MESSAGES = 12           # the newest messages a session's state is read from
OPENCODE_DB = opencode_db()

_debounce = Debounce()
_state: dict[str, dict] = {}   # {session id: what the detail pane shows}, refreshed every snapshot()


def _seconds(value) -> float | None:
    """An epoch-milliseconds value from the database, as seconds. The tables store integers;
    the message JSON sometimes stores them as strings. Anything else says nothing."""
    try:
        return int(value) / 1000
    except (TypeError, ValueError):
        return None


def _connect():
    """Open OpenCode's database read-only, or None when there is nothing to read. A missing
    file is the common case (OpenCode not installed) and stays quiet; a file that cannot be
    read, or one without the 2.x tables, is said once an hour and yields nothing."""
    path = OPENCODE_DB
    if not path.exists():
        return None
    try:
        con = sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True, timeout=1.0)
        con.row_factory = sqlite3.Row
        con.execute("SELECT 1 FROM session_v2 LIMIT 1")     # a 1.x database has no such table
        return con
    except sqlite3.Error as e:
        if _debounce.ok("database"):
            log.warning("OpenCode database %s could not be read: %r", path, e)
        return None


def snapshot(now: float | None = None) -> list[Instance]:
    """Return the OpenCode sessions worth a row (Task 4 fills this in)."""
    con = _connect()
    if con is None:
        _state.clear()
        return []
    try:
        return []
    finally:
        con.close()