# OpenCode support — implementation plan

**Goal:** add OpenCode sessions to agent-farm's list, alongside Claude Code and Codex: status
(busy / idle / waiting / unknown), subagents, repository, model, tokens and cost — collected
passively, with nothing installed or started.

**Architecture:** a new top-level module `opencode_sessions.py`, mirroring `codex_sessions.py`,
that opens OpenCode 2.x's SQLite database **strictly read-only** with the standard library's
`sqlite3` and derives each session's state from its newest messages. The collector merges the
result additively; the UI picks it up through one new `Instance` property and two small branches.
No hooks, no server, no new dependencies, no platform code (OpenCode's XDG data root is the same
on every platform, so `desktop.py` stays untouched and the no-`sys.platform` rule holds).

**Scope decisions (approved):** OpenCode 2.x only (`session_v2` family); a 1.x database yields
one debounced warning and no sessions. Pending *permission* prompts are not persisted by
OpenCode, so "waiting" covers the `question` tool only — a documented v1 gap. OpenCode does not
expose a focus target; pressing `o` for one must return an honest “can't find the window” message
rather than trying to focus a synthetic pid.

## Ground rules (AGENTS.md, test-enforced)

- Flat module layout, top-level imports, `pythonpath = .` for tests. No linter/formatter/typechecker.
- No `sys.platform` outside `desktop.py`, `mac_desktop.py`, `linux_desktop.py`
  (`tests/test_desktop.py` scans every top-level `*.py` with `ast`).
- Tests never touch the developer's real machine: autouse fixtures in `tests/conftest.py` fake
  real state. A new autouse fixture must keep tests off the real OpenCode database.
- README.md / DEVELOPMENT.md contain test-asserted claims (`tests/test_linux_docs.py` asserts:
  "Ubuntu 24.04", "Linux Mint 22.3", "agent-farm_<VERSION>_amd64.deb", "best-effort", "Wayland",
  "$XDG_CONFIG_HOME/agent-farm", "$XDG_STATE_HOME/agent-farm", "scripts/build_deb.sh", "VTE",
  "PyGObject"). Keep those strings when editing the docs.
- Build output (`.build`, `build`, `dist`, `__pycache__`) must never be tracked.
- Public-facing text uses made-up numbers and names; the repo is public.
- Commit style: match `git log --oneline` (short imperative subject lines).
- `AGENTS.md` is the developer's untracked draft: update its content, but do **not** commit it.
- No release notes for this work; releases are cut separately.

## Verified facts about OpenCode 2.5.1 (the live DB on this machine)

- DB: `~/.local/share/opencode/opencode.db`, WAL mode, read-only opens work with a live writer.
- `session_v2`: `id, parent_id, directory, title, agent, model (JSON string), time_created,
  time_updated, time_busy, time_idle, idle_outcome, time_archived, cost, tokens_input,
  tokens_output, tokens_reasoning, tokens_cache_read, tokens_cache_write` — epoch milliseconds.
- `session_message`: `id, session_id, type, seq, time_created, time_updated, data (JSON)`;
  indexed by `(session_id, seq)`. Types: `user`, `assistant`, `idle`, plus annotations
  (`synthetic`, `system`, `compaction`, …). `idle` data: `{"time": {...}, "outcome":
  "succeeded|failed|interrupted"}`. `assistant` data: `time.created/firstToken/streamed` and
  `time.completed` once done; `user` data: `text`, `time.created`.
- `session_part`: `message_id, session_id, ordinal, type, time_created, time_updated, data`;
  indexed by `(message_id, ordinal)`. Tool parts: `{"name": <tool>, "state": {"status":
  "running|completed|error", "input": {...}, ...}}`. Tool names seen: `shell` (input `command`),
  `read`/`write` (`path`), `grep`/`glob` (`pattern`, `path`), `question`
  (`questions[0].header/.question`), `webfetch` (`url`), `websearch` (`query`), `execute`
  (`code`), `skill` (`id`), `subagent` (`description`, …). Text parts: `{"text": ...}`.
- Subagents = child sessions (`parent_id` set). Archived rows: `time_archived` not null.
- `session_v2.model` is a JSON string like `{"id":"...","providerID":"...","variant":"default"}`.

## File structure

| file | change | responsibility |
|------|--------|----------------|
| `apppaths.py` | edit | `opencode_db()`: where OpenCode's database is, which agent-farm only reads |
| `opencode_sessions.py` | **new** | the whole collection: read-only DB access, status derivation, subagents, display state |
| `collector.py` | edit | `Instance.is_opencode`, `activity` fallback, merge block in `_snapshot_locked`, `focus_instance` early return |
| `main.py` | edit | `where` line, detail-pane branch, focus-tab wording |
| `tests/conftest.py` | edit | autouse `no_real_opencode` fixture |
| `tests/test_apppaths.py` | edit | path-resolution tests |
| `tests/test_opencode_sessions.py` | **new** | fixture-DB builder + all module/collector/UI tests |
| `README.md`, `DEVELOPMENT.md` | edit | supported agents, privacy paragraph, v1 limits, module map |
| `AGENTS.md` | edit (stay untracked) | env-var list |

## Task 1 — `apppaths.opencode_db()`

**Files:** `tests/test_apppaths.py` (edit), `apppaths.py` (edit).

- [ ] Add three failing tests to `tests/test_apppaths.py` (after the existing tests):

```python
def test_the_opencode_database_follows_xdg_with_an_override(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.delenv("AGENT_FARM_OPENCODE_DB", raising=False)
    assert apppaths.opencode_db() == tmp_path / "data" / "opencode" / "opencode.db"
    monkeypatch.setenv("AGENT_FARM_OPENCODE_DB", str(tmp_path / "elsewhere.db"))
    assert apppaths.opencode_db() == tmp_path / "elsewhere.db"


def test_the_opencode_database_falls_back_to_the_local_share_folder(monkeypatch, tmp_path):
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.delenv("AGENT_FARM_OPENCODE_DB", raising=False)
    monkeypatch.setattr(apppaths.Path, "home", lambda: tmp_path)
    assert apppaths.opencode_db() == tmp_path / ".local" / "share" / "opencode" / "opencode.db"


def test_the_opencode_database_ignores_a_relative_xdg_value(monkeypatch, tmp_path):
    """As the Codex events file: a relative XDG value is a misconfiguration, not a folder."""
    monkeypatch.setenv("XDG_DATA_HOME", "relative-data")
    monkeypatch.delenv("AGENT_FARM_OPENCODE_DB", raising=False)
    monkeypatch.setattr(apppaths.Path, "home", lambda: tmp_path)
    assert apppaths.opencode_db() == tmp_path / ".local" / "share" / "opencode" / "opencode.db"
```

- [ ] Run `.venv/bin/python -m pytest tests/test_apppaths.py -q` → three failures (no attribute).
- [ ] Add to `apppaths.py` after `codex_events_file()`:

```python
def opencode_db() -> Path:
    """Where OpenCode keeps its session database, which agent-farm only reads. OpenCode 2.x
    uses the XDG data root on every platform; AGENT_FARM_OPENCODE_DB moves it."""
    chosen = os.environ.get("AGENT_FARM_OPENCODE_DB")
    if chosen:
        return Path(chosen)
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    if xdg and os.path.isabs(xdg):
        return Path(xdg) / "opencode" / "opencode.db"
    return Path.home() / ".local" / "share" / "opencode" / "opencode.db"
```

- [ ] Run `tests/test_apppaths.py -q` → all pass. Commit: `apppaths: where OpenCode's database is`.

## Task 2 — module skeleton and test isolation

**Files:** `opencode_sessions.py` (**new**), `tests/conftest.py` (edit).

- [ ] Create `opencode_sessions.py` with the module docstring, imports, constants, `_seconds`,
  `_debounce`, `_state`, `_connect`, and a `snapshot()` that connects and (for now) returns
  `[]` once a connection exists. This task lands only the read-only connection skeleton:

```python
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
```

- [ ] Add the autouse fixture to `tests/conftest.py` (import `opencode_sessions` at the top,
  next to `codex_sessions`), after `no_real_codex`:

```python
@pytest.fixture(autouse=True)
def no_real_opencode(monkeypatch, tmp_path):
    """An app started in a test never opens the OpenCode database of whoever runs it."""
    monkeypatch.setattr(opencode_sessions, "OPENCODE_DB", tmp_path / "no-opencode.db")
```

- [ ] Commit: `opencode_sessions: read-only skeleton, tests kept off the real database`.

## Task 3 — status derivation from the newest messages

**Files:** `tests/test_opencode_sessions.py` (**new**), `opencode_sessions.py` (edit).

- [ ] Create `tests/test_opencode_sessions.py` with the shared helpers (they stay for every
  later task) and the fail-soft tests:

```python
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
```

- [ ] Run the file → the three fail-soft tests pass against the skeleton; the rest does not
  exist yet. Commit is deferred to the end of this task.
- [ ] Add to `opencode_sessions.py` the reading and derivation half:

```python
def _read_sessions(con) -> dict[str, sqlite3.Row]:
    """Every unarchived session — heads and children alike — keyed by id."""
    return {row["id"]: row for row in con.execute(
        "SELECT id, parent_id, directory, title, agent, model, time_created, time_updated,"
        " time_busy, time_idle, cost, tokens_input, tokens_output, tokens_reasoning,"
        " tokens_cache_read, tokens_cache_write"
        " FROM session_v2 WHERE time_archived IS NULL")}


def _read_messages(con, session_id: str) -> list[dict]:
    """The session's newest messages, oldest first: id, type, both times and the parsed data.
    A row whose data is not JSON says nothing and is skipped."""
    rows = con.execute(
        "SELECT id, type, time_created, time_updated, data FROM session_message"
        " WHERE session_id = ? ORDER BY seq DESC LIMIT ?", (session_id, RECENT_MESSAGES)).fetchall()
    out = []
    for row in reversed(rows):
        try:
            data = json.loads(row["data"])
        except (ValueError, TypeError):
            data = {}
        out.append({"id": row["id"], "type": row["type"], "ts": _seconds(row["time_created"]),
                    "evidence": _seconds(row["time_updated"]) or _seconds(row["time_created"]),
                    "data": data if isinstance(data, dict) else {}})
    return out


def _read_parts(con, message_id: str) -> list[dict]:
    """One message's parts, in order: type and parsed data."""
    out = []
    for row in con.execute("SELECT type, data FROM session_part WHERE message_id = ? ORDER BY ordinal",
                           (message_id,)):
        try:
            data = json.loads(row["data"])
        except (ValueError, TypeError):
            data = {}
        if isinstance(data, dict):
            out.append({"type": row["type"], "data": data})
    return out


_LIVE_TYPES = ("user", "assistant", "idle")   # the message types that say something about state


def _status_from(messages: list[dict], parts_of, now: float) -> tuple[str, str, float | None]:
    """(status, detail, since) from the newest messages. `parts_of(message_id)` gives a
    message's parts.

    The newest live message decides: an idle message ends the turn and its outcome becomes
    the detail; an assistant message still streaming, or one with a tool still running, is
    busy — a running question tool is waiting; a lone user message is a turn just started.
    Busy and waiting evidence past its TTL is unknown: the OpenCode service may have died
    mid-turn. Synthetic, system and compaction rows are annotations, not state."""
    for m in reversed(messages):
        if m["type"] not in _LIVE_TYPES:
            continue
        since = m["evidence"]
        if m["type"] == "idle":
            return "idle", clean_text(m["data"].get("outcome")), m["ts"] or since
        if m["type"] == "user":
            return ("unknown" if now - since > BUSY_TTL_S else "busy"), "", since
        # assistant
        running = None
        for part in parts_of(m["id"]):
            if part["type"] != "tool":
                continue
            state = part["data"].get("state")
            state = state if isinstance(state, dict) else {}
            if state.get("status") == "running":
                name = clean_text(part["data"].get("name")) or "tool"
                running = (name, _summary(name, state.get("input")))
        if running:
            name, summary = running
            waiting = name == QUESTION_TOOL
            if now - since > (WAITING_TTL_S if waiting else BUSY_TTL_S):
                return "unknown", "", since
            return ("waiting" if waiting else "busy"), f"{name}: {summary}", since
        times = m["data"].get("time")
        completed = _seconds(times.get("completed")) if isinstance(times, dict) else None
        if completed is None:
            return ("unknown" if now - since > BUSY_TTL_S else "busy"), "", since
        return "idle", "", completed
    return "unknown", "", None


def _first_line(s, n: int = 120) -> str:
    s = (s or "").strip().replace("\r", "")
    s = s.split("\n", 1)[0]
    return (s[: n - 1] + "…") if len(s) > n else s


def _summary(name: str, inp) -> str:
    """One line describing what a tool call does, from the input it was given: the command,
    the pattern, the file. The question tool's input is a list of questions with no single
    string to show, so it gets its own line."""
    if name == QUESTION_TOOL and isinstance(inp, dict):
        qs = inp.get("questions")
        if isinstance(qs, list) and qs and isinstance(qs[0], dict):
            return _first_line(qs[0].get("header") or qs[0].get("question") or "")
    if isinstance(inp, dict):
        for key in ("description", "command", "pattern", "path", "query", "url", "prompt", "id", "code"):
            v = inp.get(key)
            if isinstance(v, str) and v.strip():
                return _first_line(v)
    return name
```

- [ ] Add the derivation tests to `tests/test_opencode_sessions.py`:

```python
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
                                                  "question": "Which versions?"}]}})})])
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
                                   "questions": [{"header": "Old"}]}})})])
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
```

- [ ] `snapshot()` still returns `[]` — wire the loop now so these pass, and land
  `_synthetic_pid` / `_as_instance` below plus `_display_state` as specified in Task 4:

```python
def snapshot(now: float | None = None) -> list[Instance]:
    """Return the OpenCode sessions worth a row, with their subagents attached."""
    now = time.time() if now is None else now
    con = _connect()
    if con is None:
        _state.clear()
        return []
    try:
        sessions = _read_sessions(con)
        out = []
        for sid, row in sessions.items():
            if row["parent_id"]:
                continue                            # children hang under their head, never alone
            messages = _read_messages(con, sid)
            parts_of = lambda mid: _read_parts(con, mid)
            status, detail, since = _status_from(messages, parts_of, now)
            out.append(_as_instance(sid, row, status, detail, since))
            _state[sid] = _display_state(row, messages, parts_of, status, detail)
        return out
    finally:
        con.close()
```

```python
def _synthetic_pid(session_id: str) -> int:
    """A row key of OpenCode's own, in a range of its own: Codex's synthetic pids live from
    2_000_000_000 and must never collide."""
    number = int.from_bytes(hashlib.blake2s(session_id.encode(), digest_size=4).digest(), "big")
    return 3_000_000_000 + number % 147_000_000


def _as_instance(session_id: str, row, status: str, detail: str, since) -> Instance:
    title = clean_text(row["title"])
    short_id = session_id[-8:] or session_id
    return Instance(
        pid=_synthetic_pid(session_id), session_id=session_id,
        name=title or f"OpenCode session {short_id}",
        cwd=row["directory"] or "", kind="opencode", entrypoint="opencode",
        started_at=_seconds(row["time_created"]),
        status=status, status_detail=detail, status_since=since, alive=True,
    )
```

- [ ] Run `tests/test_opencode_sessions.py -q` → all pass. Commit:
  `opencode_sessions: status from the newest messages`.

## Task 4 — useful detail state and subagent rows

**Files:** `tests/test_opencode_sessions.py` (edit), `opencode_sessions.py` (edit).

- [ ] Add tests before implementation for:
  - an unarchived head session staying visible up to `QUIET_KEEP_S` after `time_updated`, then
    disappearing; archived heads and child sessions never appear as top-level instances;
  - a child becoming an `Agent` under its parent with a stable ID, display name, model/agent type,
    description from its latest user prompt, and a state mapped from the child's status;
  - a missing parent not promoting the child to a head;
  - stable, deterministic OpenCode synthetic pids which do not overlap the Codex pid range;
  - malformed optional JSON/model values degrading to empty display fields rather than failing
    collection; and parsed provider/model/variant, token totals and cost being available to detail;
  - the detail-state accessor returning a safe empty mapping for unknown session IDs.
- [ ] Run each new focused test and confirm it fails for the expected missing behavior.
- [ ] Implement the retention filter using `time_updated` (epoch ms), retaining rows whose age is
  at most 24 hours; do not use `time_busy` as “last activity,” since it can precede a later idle.
  Keep children in the all-session map for attachment, but only create top-level `Instance`s for
  qualifying heads. Do not invent a head when a parent is absent or archived.
- [ ] Attach children to their head as `Agent`s. Give each child a stable `agent_id` based on its
  session ID; use its OpenCode `agent` as `agent_type`, title as name (with a short-ID fallback),
  model and the newest user text as description. Map busy/waiting to `running`, idle to `dormant`,
  unknown to `stale`; never mark these persisted child sessions archived merely because they are
  older than the current turn. Keep them within the parent instance's visible child list.
- [ ] Implement `_display_state(row, messages, parts_of, status, detail)` and
  `display_state(session_id)`. Keep the state in the existing module-level `_state`, replacing
  each snapshot's values and dropping IDs no longer present. Include decoded model/provider/
  variant; input, output, reasoning and cache token counts; cost; last user prompt and timestamp;
  last assistant text and timestamp; and the active tool name/summary/timestamp. Sanitize all
  persisted text with `collector.clean_text`; limit prompt/message text to reasonable display
  lengths. Never include full tool arguments, raw JSON, or conversation history.
- [ ] Model JSON may be absent, malformed, or missing fields. Display a concise model string
  (`providerID / id`, with variant when present) only when values exist. Derive total context
  tokens from the token columns without double-counting cache fields; preserve individual counts
  separately for detail. Add tests that pin the chosen total-token formula.
- [ ] Run `tests/test_opencode_sessions.py -q`; commit:
  `opencode_sessions: retain recent sessions and attach child agents`.

## Task 5 — merge into the collector

**Files:** `tests/test_opencode_sessions.py` (edit), `collector.py` (edit).

- [ ] Add a collector integration test following `test_codex_sessions.py`: point
  `collector.SESSIONS_DIR` at an empty temporary folder, set `_process_table` to `[]`, monkeypatch
  `opencode_sessions.snapshot()` to return a known OpenCode instance, and assert it is included
  without disturbing normal Claude/Codex collection. Also verify a thrown OpenCode exception is
  debounced and does not blank other instances.
- [ ] Add `Instance.is_opencode`, keyed by `entrypoint == "opencode"`, and make `Instance.activity`
  use OpenCode display state when there is no Claude transcript: running tool summary first,
  otherwise the last assistant text, otherwise a short busy placeholder. Waiting rows should show
  the question summary from `status_detail`.
- [ ] In `_snapshot_locked()`, add an additive OpenCode merge beside Codex's block. Give every
  returned row `git_info(cwd)` when it has a working directory; do not pass it through process,
  shell, transcript or host-session collection. Debounce integration failures.
- [ ] `focus_instance()` must immediately return `(False, "can't find the window OpenCode is running in")`
  for an OpenCode row. Add a test proving the platform session host is not asked to focus its
  synthetic pid. Update the collector one-shot dump to require no OpenCode process launch.
- [ ] Run focused collector and existing Codex tests. Commit:
  `collector: merge read-only OpenCode sessions`.

## Task 6 — detail pane and focus wording

**Files:** `tests/test_opencode_sessions.py` (edit), `main.py` (edit).

- [ ] Test an OpenCode instance detail pane in a temporary git repository. It should show status,
  working directory/repository/branch, model, start age, token usage, cost, last prompt and
  current tool/last message where present; it must not claim there is a transcript, terminal, or
  selectable desktop window.
- [ ] Add an OpenCode-specific detail branch after the shared status/cwd/git lines. Use
  `opencode_sessions.display_state(i.session_id)` and the existing `fmt_tokens`/`fmt_age` helpers.
  Return before Claude transcript rendering, as Codex does. Show only locally persisted metadata
  and text already chosen for display.
- [ ] Update `action_focus_tab` label so OpenCode is identified as OpenCode, not as the synthetic
  pid/TTY. Verify the failure notification reports the honest “can't find the window” reason;
  no platform host is invoked.
- [ ] Run focused UI tests. Commit: `main: show OpenCode session details`.

## Task 7 — public and developer documentation

**Files:** `README.md`, `DEVELOPMENT.md`, `AGENTS.md` (edit; leave untracked).

- [ ] Update README's opening claim and supported-agent description to include OpenCode alongside
  Claude Code and Codex. Explain that OpenCode support is passive/read-only, local, and automatic
  when a supported database exists; it needs no hooks, server, or opt-in.
- [ ] Preserve every string asserted by `tests/test_linux_docs.py` and the existing Codex guide
  links/instructions. Keep the claim that agent-farm sends no session data off-device except the
  already documented optional agent-grange reporting.
- [ ] Document that only OpenCode 2.x is supported; v1/malformed/unavailable DBs fail soft; the
  collector reads SQLite in read-only mode; the database path is
  `$XDG_DATA_HOME/opencode/opencode.db` or `~/.local/share/opencode/opencode.db`, overridden by
  `AGENT_FARM_OPENCODE_DB`; permission waits cannot be detected, only the persisted question tool;
  and `o` cannot locate an OpenCode window.
- [ ] Update DEVELOPMENT's module map and env-var list, and add `AGENT_FARM_OPENCODE_DB` to the
  untracked `AGENTS.md` env-var list without staging/committing that file.
- [ ] Run `tests/test_linux_docs.py -q` and inspect the rendered documentation changes. Commit:
  `docs: describe passive OpenCode support`.

## Task 8 — verification and final inspection

- [ ] Run the focused suite: `.venv/bin/python -m pytest tests/test_apppaths.py tests/test_opencode_sessions.py -q`.
- [ ] Run relevant existing regression suites for collector, UI, desktop and documentation changes.
- [ ] Run the full suite: `.venv/bin/python -m pytest -q` (the repo notes ~6 minutes; rerun flaky
  Linux window smoke tests before treating a timed failure as a regression).
- [ ] Review `git diff --check`, `git status`, and the final diff. Confirm no dependency/lockfile,
  platform-interface, `sys.platform`, release-note, or build-output changes; do not include
  untracked `AGENTS.md` in the commit.
- [ ] If the user still wants a live one-shot check, run `.venv/bin/python collector.py` only after
  tests pass; it reads this machine's real OpenCode DB and must not write to it. Report that check
  separately from test results.

## Implementation notes / invariants

- All timestamps in OpenCode's columns and nested JSON are epoch milliseconds; convert once to
  seconds. Do not infer a live status from `session_v2.time_busy` alone.
- Every SQLite connection uses URI `mode=ro`, closes in `finally`, and performs no schema
  migration, pragma write, checkpoint, or WAL operation. Bind user/session values as SQL
  parameters. A missing file is quiet; unreadable/corrupt/1.x databases produce one debounced
  warning and no rows.
- To keep per-tick cost bounded, query the newest 12 messages per session and parts only for those
  messages. Ignore annotation message types when deriving status. The newest user message means
  turn-started/busy; completed assistant means idle; assistant without completion or with a
  running tool means busy; running `question` means waiting; busy/waiting older than their TTL
  means unknown. Newest `idle` outcome is the detail.
- Clear stale `_state` entries on every successful snapshot and when the DB is unavailable. Guard
  individual malformed JSON/fields; a corrupt optional value must not suppress all other rows.
- The new module imports no platform module and contains no `sys.platform` access. OpenCode's XDG
  data location is shared across supported hosts, so `desktop.py` and platform modules stay
  unchanged.

## Review checklist

- [ ] Read-only connection is demonstrably opened with `mode=ro`; tests verify no writes and test
  isolation redirects the module constant to a temporary path.
- [ ] 1.x, corrupt, missing, archived, stale, parentless-child, malformed JSON, and timestamp
  boundary cases are covered.
- [ ] OpenCode synthetic pid range is disjoint from Codex's and stable for a given session ID.
- [ ] Child sessions are agents under heads, not duplicate roots.
- [ ] UI never presents OpenCode as a Claude/Codex transcript or claims it can focus a window.
- [ ] README and DEVELOPMENT claims match implementation, with all asserted Linux documentation
  strings intact.
