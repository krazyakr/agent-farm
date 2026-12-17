import json
import logging
import sqlite3
import time

import pytest

import codex_sessions
import collector
import grange
import main
import opencode_sessions
from collector import Instance
from helpers import Debounce

NOW = time.time()
MS = int(NOW * 1000)


def ms(seconds: float) -> int:
    return int(seconds * 1000)


def _session(sid: str, **over) -> dict:
    """A session_v2 row shaped like OpenCode's, recent by default."""
    row = {"id": sid, "parent_id": None, "directory": "/repo", "title": f"Task {sid}",
           "agent": "build", "model": '{"id":"m1","providerID":"p1"}',
           "time_created": MS - 3_600_000, "time_updated": MS - 60_000,
           "time_busy": MS - 120_000, "time_idle": MS - 60_000, "cost": 0.0,
           "tokens_input": 100, "tokens_output": 20, "tokens_reasoning": 0,
           "tokens_cache_read": 0, "tokens_cache_write": 0}
    row.update(over)
    return row


def _message(sid: str, mtype: str, seq: int, ts: float, **data) -> tuple:
    """A session_message row: (id, session_id, type, seq, time_created, time_updated, data)."""
    return (f"msg_{sid}_{seq}", sid, mtype, seq, ms(ts), ms(ts), json.dumps(data))


def _part(message_id: str, sid: str, ordinal: int, ptype: str, ts: float, data: dict) -> tuple:
    """A session_part row: (message_id, session_id, ordinal, type, times, data)."""
    return (message_id, sid, ordinal, ptype, ms(ts), ms(ts), json.dumps(data))


def _make_db(path, sessions=(), messages=(), parts=()):
    """A database with OpenCode's table shapes; the code reads only what is here."""
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE session_v2 (
            id text PRIMARY KEY, parent_id text, directory text NOT NULL, title text,
            agent text, model text, time_created integer NOT NULL, time_updated integer NOT NULL,
            time_busy integer, time_idle integer, idle_outcome text, time_archived integer,
            cost real DEFAULT 0 NOT NULL, tokens_input integer DEFAULT 0 NOT NULL,
            tokens_output integer DEFAULT 0 NOT NULL, tokens_reasoning integer DEFAULT 0 NOT NULL,
            tokens_cache_read integer DEFAULT 0 NOT NULL, tokens_cache_write integer DEFAULT 0 NOT NULL);
        CREATE TABLE session_message (
            id text PRIMARY KEY, session_id text NOT NULL, type text NOT NULL, seq integer NOT NULL,
            time_created integer NOT NULL, time_updated integer NOT NULL, data text NOT NULL);
        CREATE TABLE session_part (
            message_id text NOT NULL, session_id text NOT NULL, ordinal integer NOT NULL,
            type text NOT NULL, time_created integer NOT NULL, time_updated integer NOT NULL,
            data text NOT NULL, PRIMARY KEY (message_id, ordinal));
    """)
    for row in sessions:
        cols = ", ".join(row)
        con.execute(f"INSERT INTO session_v2 ({cols}) VALUES ({', '.join('?' * len(row))})",
                    tuple(row.values()))
    for row in messages:
        con.execute("INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)", row)
    for row in parts:
        con.execute("INSERT INTO session_part VALUES (?, ?, ?, ?, ?, ?, ?)", row)
    con.commit()
    con.close()
    return path


def test_a_missing_database_yields_no_sessions_quietly(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(opencode_sessions, "OPENCODE_DB", tmp_path / "no-such.db")
    with caplog.at_level(logging.WARNING, logger="agent_farm.opencode"):
        assert opencode_sessions.snapshot(now=NOW) == []
    assert not caplog.records


def test_a_corrupt_database_yields_no_sessions(tmp_path, monkeypatch):
    db = tmp_path / "opencode.db"
    db.write_bytes(b"this is not a database" * 100)
    monkeypatch.setattr(opencode_sessions, "OPENCODE_DB", db)
    assert opencode_sessions.snapshot(now=NOW) == []


def test_a_database_without_the_v2_tables_yields_nothing_and_says_so_once(tmp_path, monkeypatch, caplog):
    """A 1.x install keeps older tables in the same file; agent-farm supports 2.x only."""
    db = tmp_path / "opencode.db"
    sqlite3.connect(db).executescript("CREATE TABLE session (id text PRIMARY KEY)")
    monkeypatch.setattr(opencode_sessions, "OPENCODE_DB", db)
    monkeypatch.setattr(opencode_sessions, "_debounce", Debounce())
    with caplog.at_level(logging.WARNING, logger="agent_farm.opencode"):
        assert opencode_sessions.snapshot(now=NOW) == []
        assert opencode_sessions.snapshot(now=NOW) == []
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1
    assert all("hunter2" not in r.getMessage() for r in warnings)


def test_a_session_whose_newest_message_is_idle_is_listed_idle_with_its_outcome(tmp_path, monkeypatch):
    db = _make_db(tmp_path / "opencode.db", sessions=[_session("ses_idle")],
                  messages=[_message("ses_idle", "idle", 1, NOW - 60, outcome="succeeded")])
    monkeypatch.setattr(opencode_sessions, "OPENCODE_DB", db)
    [inst] = opencode_sessions.snapshot(now=NOW)
    assert (inst.status, inst.status_detail) == ("idle", "succeeded")
    assert (inst.entrypoint, inst.kind, inst.session_id) == ("opencode", "opencode", "ses_idle")
    assert inst.name == "Task ses_idle" and inst.cwd == "/repo" and inst.alive


def test_a_streaming_assistant_message_is_busy(tmp_path, monkeypatch):
    db = _make_db(tmp_path / "opencode.db", sessions=[_session("ses_b")],
                  messages=[_message("ses_b", "assistant", 1, NOW - 30,
                                     time={"created": ms(NOW - 30)})])   # no completed: still streaming
    monkeypatch.setattr(opencode_sessions, "OPENCODE_DB", db)
    [inst] = opencode_sessions.snapshot(now=NOW)
    assert (inst.status, inst.status_detail) == ("busy", "")


def test_a_running_tool_makes_the_session_busy_with_a_summary_of_what_it_does(tmp_path, monkeypatch):
    db = _make_db(tmp_path / "opencode.db", sessions=[_session("ses_t")],
                  messages=[_message("ses_t", "assistant", 1, NOW - 30,
                                     time={"created": ms(NOW - 30)})],
                  parts=[_part("msg_ses_t_1", "ses_t", 0, "tool", NOW - 30,
                               {"name": "shell", "state": {"status": "running",
                                                           "input": {"command": "pytest -q"}}})])
    monkeypatch.setattr(opencode_sessions, "OPENCODE_DB", db)
    [inst] = opencode_sessions.snapshot(now=NOW)
    assert inst.status == "busy" and inst.status_detail == "shell: pytest -q"


def test_a_running_question_tool_makes_the_session_wait(tmp_path, monkeypatch):
    db = _make_db(tmp_path / "opencode.db", sessions=[_session("ses_q")],
                  messages=[_message("ses_q", "assistant", 1, NOW - 30,
                                     time={"created": ms(NOW - 30)})],
                  parts=[_part("msg_ses_q_1", "ses_q", 0, "tool", NOW - 30,
                               {"name": "question", "state": {"status": "running", "input": {
                                   "questions": [{"header": "Version scope",
                                                  "question": "Which versions?"}]}}})])
    monkeypatch.setattr(opencode_sessions, "OPENCODE_DB", db)
    [inst] = opencode_sessions.snapshot(now=NOW)
    assert inst.status == "waiting" and inst.status_detail == "question: Version scope"


def test_a_lone_user_message_is_a_turn_just_started(tmp_path, monkeypatch):
    db = _make_db(tmp_path / "opencode.db", sessions=[_session("ses_u")],
                  messages=[_message("ses_u", "user", 1, NOW - 5, text="go")])
    monkeypatch.setattr(opencode_sessions, "OPENCODE_DB", db)
    [inst] = opencode_sessions.snapshot(now=NOW)
    assert (inst.status, inst.status_detail) == ("busy", "")


def test_busy_and_waiting_evidence_past_its_ttl_is_unknown(tmp_path, monkeypatch):
    old_busy = NOW - (opencode_sessions.BUSY_TTL_S + 30)
    old_wait = NOW - (opencode_sessions.WAITING_TTL_S + 30)
    db = _make_db(tmp_path / "opencode.db",
                  sessions=[_session("ses_old"), _session("ses_w")],
                  messages=[_message("ses_old", "assistant", 1, old_busy,
                                     time={"created": ms(old_busy)}),
                            _message("ses_w", "assistant", 1, old_wait,
                                     time={"created": ms(old_wait)})],
                  parts=[_part("msg_ses_w_1", "ses_w", 0, "tool", old_wait,
                               {"name": "question", "state": {"status": "running", "input": {
                                   "questions": [{"header": "Old"}]}}})])
    monkeypatch.setattr(opencode_sessions, "OPENCODE_DB", db)
    got = {i.session_id: i.status for i in opencode_sessions.snapshot(now=NOW)}
    assert got == {"ses_old": "unknown", "ses_w": "unknown"}


def test_annotation_messages_do_not_decide_the_state(tmp_path, monkeypatch):
    """A background-shell result or a system row says nothing about whether a turn runs."""
    db = _make_db(tmp_path / "opencode.db", sessions=[_session("ses_a")],
                  messages=[_message("ses_a", "idle", 1, NOW - 300, outcome="succeeded"),
                            _message("ses_a", "synthetic", 2, NOW - 200, text="done"),
                            _message("ses_a", "system", 3, NOW - 100, text="notice")])
    monkeypatch.setattr(opencode_sessions, "OPENCODE_DB", db)
    [inst] = opencode_sessions.snapshot(now=NOW)
    assert inst.status == "idle" and inst.status_detail == "succeeded"
