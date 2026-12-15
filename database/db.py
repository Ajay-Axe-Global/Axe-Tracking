"""
Axe-Tracking database (SQLite).

SQLite needs no server and no connection pool: each thread gets its own
connection (thread-local), WAL mode lets the UI read while a run writes.

Tables
  runs             one row per job: terminals / client / compare
  source_files     every original file kept for audit (path + sha256 + mail id)
  master_visits    Phase 1: terminal vessel calls, normalised (one row per visit per day)
  input_shipments  Phase 2: client shipments from the export Excel
  vessel_aliases   extra names for a vessel (alias -> canonical)
  results          Phase 3: comparison outcome per shipment

Run directly to create / upgrade the tables:
    python database/db.py
"""
import os
import sys
import json
import sqlite3
import hashlib
import threading
from contextlib import contextmanager
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_type    TEXT NOT NULL,              -- terminals | client | compare
    client      TEXT,                       -- client key for client / compare runs
    run_date    TEXT NOT NULL,              -- YYYY-MM-DD (business day)
    status      TEXT NOT NULL DEFAULT 'running',   -- running | ok | partial | failed
    message     TEXT,
    started_at  TEXT NOT NULL,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS source_files (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id      INTEGER REFERENCES runs(id),
    kind        TEXT NOT NULL,              -- terminal | client
    source      TEXT NOT NULL,              -- ECT / RWG / APM / client key
    path        TEXT NOT NULL,
    sha256      TEXT,
    mail_id     TEXT,                       -- Gmail message id for client exports
    received_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS master_visits (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id        INTEGER REFERENCES runs(id),
    run_date      TEXT NOT NULL,
    source        TEXT NOT NULL,            -- ECT | RWG | APM
    terminal      TEXT NOT NULL,            -- Delta / Delta II / Euromax / RWG / APM
    vessel        TEXT NOT NULL,
    vessel_norm   TEXT NOT NULL,
    visit_no      TEXT,
    visit_key     TEXT NOT NULL,            -- visit_no, or vessel|eta date when there is none
    operator      TEXT,
    modality      TEXT,
    status        TEXT,
    eta_kind      TEXT,                     -- ETA | ATA
    eta           TEXT,                     -- ISO datetime (ETA or ATA)
    etd           TEXT,
    cargo_opening TEXT,
    cargo_closing TEXT,
    raw_json      TEXT,
    UNIQUE (run_date, source, visit_key)
);
CREATE INDEX IF NOT EXISTS ix_master_day_vessel ON master_visits (run_date, vessel_norm);

CREATE TABLE IF NOT EXISTS input_shipments (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id        INTEGER REFERENCES runs(id),
    file_id       INTEGER REFERENCES source_files(id),
    client        TEXT NOT NULL,
    shipment_id   TEXT NOT NULL,
    vessel        TEXT,
    client_eta    TEXT,                     -- Update arrival date (ISO)
    client_etd    TEXT,                     -- Update departure date (ISO)
    dest_terminal TEXT,                     -- normalised: Delta / Euromax / RWG / APM / ...
    dest_terminal_raw TEXT,
    container_no  TEXT,
    pol           TEXT,
    pod           TEXT,
    consignee     TEXT,
    customer      TEXT,
    carrier       TEXT,
    raw_json      TEXT
);
CREATE INDEX IF NOT EXISTS ix_input_run ON input_shipments (run_id);

CREATE TABLE IF NOT EXISTS vessel_aliases (
    alias      TEXT PRIMARY KEY,            -- normalised alias
    canonical  TEXT NOT NULL,               -- normalised canonical name
    operator   TEXT
);

CREATE TABLE IF NOT EXISTS results (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id         INTEGER REFERENCES runs(id),
    input_id       INTEGER REFERENCES input_shipments(id),
    client         TEXT NOT NULL,
    shipment_id    TEXT NOT NULL,
    container_no   TEXT,
    vessel         TEXT,
    terminal       TEXT,
    visit_no       TEXT,
    client_eta     TEXT,
    terminal_eta   TEXT,
    terminal_etd   TEXT,
    eta_kind       TEXT,
    deviation_days INTEGER,
    outcome        TEXT NOT NULL,
    match_tier     TEXT,                    -- exact | alias | fuzzy | none
    needs_review   INTEGER NOT NULL,
    workflow_state TEXT NOT NULL DEFAULT 'open',   -- set by the operator only
    note           TEXT,
    context_json   TEXT,                    -- container, POL, POD, consignee, customer
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    UNIQUE (run_id, input_id)
);
CREATE INDEX IF NOT EXISTS ix_results_client ON results (client, run_id);
"""

_local = threading.local()


def now():
    return datetime.now().isoformat(timespec="seconds")


def connect():
    """This thread's connection (created on first use)."""
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = sqlite3.connect(config.DB_PATH, timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=30000")
        _local.conn = conn
    return conn


@contextmanager
def transaction():
    conn = connect()
    try:
        conn.execute("BEGIN")
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def init():
    c = connect()
    c.executescript(SCHEMA)
    cols = {r[1] for r in c.execute("PRAGMA table_info(results)")}
    for col in ("terminal_etd", "portal_status", "portal_at"):   # added after the first release
        if col not in cols:
            c.execute(f"ALTER TABLE results ADD COLUMN {col} TEXT")
    c.commit()


def query(sql, params=()):
    return [dict(r) for r in connect().execute(sql, params).fetchall()]


def query_one(sql, params=()):
    r = connect().execute(sql, params).fetchone()
    return dict(r) if r else None


# ─── runs ──────────────────────────────────────────────────────────────────────

def start_run(run_type, run_date, client=None):
    with transaction() as c:
        cur = c.execute(
            "INSERT INTO runs (run_type, client, run_date, status, started_at) VALUES (?,?,?,?,?)",
            (run_type, client, run_date, "running", now()))
        return cur.lastrowid


def finish_run(run_id, status, message=""):
    with transaction() as c:
        c.execute("UPDATE runs SET status=?, message=?, finished_at=? WHERE id=?",
                  (status, message, now(), run_id))


def set_run_message(run_id, message):
    with transaction() as c:
        c.execute("UPDATE runs SET message=? WHERE id=?", (message, run_id))


def latest_runs(limit=30):
    return query("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,))


# ─── files ─────────────────────────────────────────────────────────────────────

def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def add_file(run_id, kind, source, path, mail_id=None):
    with transaction() as c:
        cur = c.execute(
            "INSERT INTO source_files (run_id, kind, source, path, sha256, mail_id, received_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (run_id, kind, source, path, sha256(path), mail_id, now()))
        return cur.lastrowid


def file_for_mail(mail_id):
    return query_one("SELECT * FROM source_files WHERE mail_id=?", (mail_id,))


# ─── master ────────────────────────────────────────────────────────────────────

_MASTER_COLS = ("run_id", "run_date", "source", "terminal", "vessel", "vessel_norm", "visit_no",
                "visit_key", "operator", "modality", "status", "eta_kind", "eta", "etd",
                "cargo_opening", "cargo_closing", "raw_json")


def replace_master(run_id, run_date, source, rows):
    """Replace one source's rows for the day (a re-run the same day overwrites)."""
    with transaction() as c:
        c.execute("DELETE FROM master_visits WHERE run_date=? AND source=?", (run_date, source))
        for r in rows:
            r = dict(r, run_id=run_id, run_date=run_date, source=source)
            r["raw_json"] = json.dumps(r.get("raw_json") or {}, default=str, ensure_ascii=False)
            c.execute(
                f"INSERT OR REPLACE INTO master_visits ({','.join(_MASTER_COLS)}) "
                f"VALUES ({','.join('?' * len(_MASTER_COLS))})",
                [r.get(k) for k in _MASTER_COLS])
    return len(rows)


def master_date(on_or_before=None):
    """Latest day that has master data (on or before the given day)."""
    if on_or_before:
        r = query_one("SELECT MAX(run_date) d FROM master_visits WHERE run_date<=?", (on_or_before,))
    else:
        r = query_one("SELECT MAX(run_date) d FROM master_visits")
    return r["d"] if r else None


def master_rows(run_date):
    return query("SELECT * FROM master_visits WHERE run_date=?", (run_date,))


_LATEST_PER_SOURCE = ("SELECT source, MAX(run_date) d FROM master_visits "
                      "WHERE (? IS NULL OR run_date<=?) GROUP BY source")


def master_current(on_or_before=None):
    """The master used for comparisons: for each terminal, its newest day.
    A day where only some terminals were run keeps the others from their last run."""
    out = []
    for s in query(_LATEST_PER_SOURCE, (on_or_before, on_or_before)):
        out += query("SELECT * FROM master_visits WHERE source=? AND run_date=?", (s["source"], s["d"]))
    return out


def master_summary(run_date=None):
    """Per terminal: number of calls and the day they were fetched (newest day per terminal)."""
    out = []
    for s in query(_LATEST_PER_SOURCE, (run_date, run_date)):
        n = query_one("SELECT COUNT(*) n FROM master_visits WHERE source=? AND run_date=?",
                      (s["source"], s["d"]))["n"]
        out.append({"source": s["source"], "n": n, "run_date": s["d"]})
    return out


# ─── input ─────────────────────────────────────────────────────────────────────

_INPUT_COLS = ("run_id", "file_id", "client", "shipment_id", "vessel", "client_eta", "client_etd",
               "dest_terminal", "dest_terminal_raw", "container_no", "pol", "pod", "consignee",
               "customer", "carrier", "raw_json")


def add_inputs(run_id, file_id, client, rows):
    with transaction() as c:
        for r in rows:
            r = dict(r, run_id=run_id, file_id=file_id, client=client)
            r["raw_json"] = json.dumps(r.get("raw_json") or {}, default=str, ensure_ascii=False)
            c.execute(
                f"INSERT INTO input_shipments ({','.join(_INPUT_COLS)}) "
                f"VALUES ({','.join('?' * len(_INPUT_COLS))})",
                [r.get(k) for k in _INPUT_COLS])
    return len(rows)


def input_rows(run_id):
    return query("SELECT * FROM input_shipments WHERE run_id=? ORDER BY id", (run_id,))


def aliases():
    return {r["alias"]: r for r in query("SELECT * FROM vessel_aliases")}


# ─── results ───────────────────────────────────────────────────────────────────

_RESULT_COLS = ("run_id", "input_id", "client", "shipment_id", "container_no", "vessel", "terminal", "visit_no", "client_eta",
                "terminal_eta", "terminal_etd", "eta_kind", "deviation_days", "outcome", "match_tier",
                "needs_review", "workflow_state", "note", "context_json", "created_at", "updated_at")


def save_results(run_id, client, rows):
    """Store results. workflow_state is carried over from the shipment's previous
    result: the operator's decision is never reset by a new comparison."""
    ts = now()
    with transaction() as c:
        # a shipment can have several containers: one row each, keyed shipment + container
        prev = {(r["shipment_id"], r["container_no"] or ""): r["workflow_state"] for r in c.execute(
            "SELECT shipment_id, container_no, workflow_state FROM results WHERE client=? AND id IN "
            "(SELECT MAX(id) FROM results WHERE client=? GROUP BY shipment_id, container_no)",
            (client, client))}
        for r in rows:
            r = dict(r, run_id=run_id, client=client, created_at=ts, updated_at=ts)
            key = (r["shipment_id"], r.get("container_no") or "")
            r["workflow_state"] = prev.get(key, "open" if r["needs_review"] else "closed")
            r["context_json"] = json.dumps(r.get("context_json") or {}, ensure_ascii=False)
            c.execute(
                f"INSERT OR REPLACE INTO results ({','.join(_RESULT_COLS)}) "
                f"VALUES ({','.join('?' * len(_RESULT_COLS))})",
                [r.get(k) for k in _RESULT_COLS])
    return len(rows)


def latest_results(client=None):
    """Results of the latest compare run, per client (or all clients)."""
    sql = ("SELECT r.* FROM results r WHERE r.run_id IN "
           "(SELECT MAX(run_id) FROM results GROUP BY client)")
    params = ()
    if client:
        sql += " AND r.client=?"
        params = (client,)
    return query(sql + " ORDER BY r.client, r.needs_review DESC, r.shipment_id", params)


def client_stats():
    """Per client: last client run + outcome counts of the latest comparison."""
    out = {}
    for r in query("SELECT * FROM runs WHERE run_type='client' AND id IN "
                   "(SELECT MAX(id) FROM runs WHERE run_type='client' GROUP BY client)"):
        out.setdefault(r["client"], {})["last_run"] = r
    for r in query("SELECT client, run_id, outcome, COUNT(*) n, SUM(needs_review) review, "
                   "SUM(CASE WHEN workflow_state IN ('open','in_progress') AND needs_review=1 "
                   "THEN 1 ELSE 0 END) open_items FROM results WHERE run_id IN "
                   "(SELECT MAX(run_id) FROM results GROUP BY client) GROUP BY client, outcome"):
        c = out.setdefault(r["client"], {})
        c.setdefault("outcomes", {})[r["outcome"]] = r["n"]
        c["total"] = c.get("total", 0) + r["n"]
        c["review"] = c.get("review", 0) + (r["review"] or 0)
        c["open"] = c.get("open", 0) + (r["open_items"] or 0)
        c["compare_run"] = r["run_id"]
    return out


def set_portal_status(result_ids, status):
    """Outcome of posting the ETA change in the client portal. A message that was
    really sent marks the result 'corrected' (the operator chose to send it)."""
    ts = now()
    with transaction() as c:
        for rid in result_ids:
            c.execute("UPDATE results SET portal_status=?, portal_at=?, updated_at=? WHERE id=?",
                      (status, ts, ts, rid))
            if status.startswith("done"):
                c.execute("UPDATE results SET workflow_state='corrected' WHERE id=?", (rid,))


def set_workflow_state(result_id, state):
    with transaction() as c:
        c.execute("UPDATE results SET workflow_state=?, updated_at=? WHERE id=?",
                  (state, now(), result_id))


if __name__ == "__main__":
    init()
    print(f"Database ready: {config.DB_PATH}")
    for t in ("runs", "source_files", "master_visits", "input_shipments", "vessel_aliases", "results"):
        print(f"  {t:<16} {query_one(f'SELECT COUNT(*) n FROM {t}')['n']} rows")
