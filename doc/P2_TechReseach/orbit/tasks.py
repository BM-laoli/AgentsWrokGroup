"""Task storage and the event history visible to one delivery."""
import json
from uuid import uuid4

from .project import ROOT

WAITING = ("queued", "waiting_dependency", "waiting_reply", "backoff", "waiting_lock", "waiting_approval")
ACTIVE = ("running", "stopping", *WAITING)


class Conflict(ValueError):
    pass


class QueueFull(Conflict):
    pass


def append(db, thread, key, run_id, event):
    return db.execute("""INSERT INTO events(thread,task_id,run_id,payload)
                         VALUES (?,?,?,?)""",
                      (thread, key, run_id, json.dumps(event, ensure_ascii=False))).lastrowid


def _migrate_runs(db):
    # The old scheduler reused one row across handoffs. Its tail can be a
    # tool call or an error, and other threads may interleave in the range.
    for old in db.execute("SELECT * FROM legacy_runs"):
        key, run = old["id"], uuid4().hex
        bounds = old["thread"], old["first_seq"], old["last_seq"]
        trigger = db.execute("""
            SELECT seq FROM events WHERE thread=? AND seq BETWEEN ? AND ?
              AND json_extract(payload,'$.type')='message'
            ORDER BY seq DESC LIMIT 1""", bounds).fetchone()
        if trigger is None:
            raise ValueError(f"旧任务 {key} 缺少派单消息")
        db.execute("INSERT INTO tasks(id,thread,first_seq,remaining,root) VALUES (?,?,?,?,?)",
                   (key, old["thread"], old["first_seq"], old["remaining"], str(ROOT)))
        db.execute("INSERT INTO runs(id,task_id,agent,trigger_seq,state,wrote) VALUES (?,?,?,?,?,?)",
                   (run, key, old["agent"], trigger["seq"], old["state"], old["wrote"]))
        db.execute("""UPDATE events SET task_id=?,run_id=?
                      WHERE thread=? AND seq BETWEEN ? AND ?""", (key, run, *bounds))
    db.execute("DROP TABLE legacy_runs")


def prepare(db):
    """Upgrade in the caller's BEGIN IMMEDIATE transaction, before recovery."""
    db.execute("""CREATE TABLE IF NOT EXISTS events(
        seq INTEGER PRIMARY KEY, thread TEXT NOT NULL, payload TEXT NOT NULL)""")
    columns = {row["name"] for row in db.execute("PRAGMA table_info(events)")}
    for name in ("task_id", "run_id"):
        if name not in columns:
            db.execute(f"ALTER TABLE events ADD COLUMN {name} TEXT")
    db.execute("CREATE INDEX IF NOT EXISTS by_thread ON events(thread,seq)")
    db.execute("DROP INDEX IF EXISTS active_thread")
    legacy = any(row["name"] == "first_seq" for row in db.execute("PRAGMA table_info(runs)"))
    if legacy:
        db.execute("ALTER TABLE runs RENAME TO legacy_runs")
    db.execute("""CREATE TABLE IF NOT EXISTS tasks(
        id TEXT PRIMARY KEY, thread TEXT, first_seq INTEGER, remaining INTEGER, root TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS task_targets(
        task_id TEXT PRIMARY KEY, filename TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS delegated(
        child TEXT PRIMARY KEY, parent_run TEXT UNIQUE NOT NULL, check_at REAL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS released_versions(
        project TEXT, path TEXT, revision TEXT, task_id TEXT, call_id TEXT UNIQUE,
        PRIMARY KEY(project,path,revision))""")
    db.execute("""CREATE TABLE IF NOT EXISTS runs(
        id TEXT PRIMARY KEY, task_id TEXT, agent TEXT, trigger_seq INTEGER,
        state TEXT, wrote INTEGER DEFAULT 0)""")
    if legacy:
        _migrate_runs(db)
    # Replace the old three-state partial index during the same upgrade.
    db.execute("DROP INDEX IF EXISTS active_task")
    db.execute(f"CREATE UNIQUE INDEX active_task ON runs(task_id) WHERE state IN {ACTIVE}")
    db.execute("""CREATE TABLE IF NOT EXISTS run_policy(
        run_id TEXT PRIMARY KEY, ready_seq INTEGER UNIQUE, priority INTEGER NOT NULL DEFAULT 0,
        overtaken INTEGER NOT NULL DEFAULT 0, dependency TEXT, reply_from TEXT, retry_at REAL,
        generation INTEGER NOT NULL DEFAULT 0, initial_budget INTEGER)""")
    columns = {row["name"] for row in db.execute("PRAGMA table_info(run_policy)")}
    if "generation" not in columns:
        db.execute("ALTER TABLE run_policy ADD COLUMN generation INTEGER NOT NULL DEFAULT 0")
    if "initial_budget" not in columns:
        # Older balances may have been spent or split. Never infer the original limit.
        db.execute("ALTER TABLE run_policy ADD COLUMN initial_budget INTEGER")
    db.execute("""INSERT INTO run_policy(run_id,ready_seq)
                  SELECT id,trigger_seq FROM runs
                  WHERE NOT EXISTS (SELECT 1 FROM run_policy WHERE run_id=runs.id)""")
    db.execute("CREATE INDEX IF NOT EXISTS delayed ON run_policy(retry_at) WHERE retry_at IS NOT NULL")
    db.execute("CREATE INDEX IF NOT EXISTS run_queue ON runs(agent,state,trigger_seq)")
    db.execute("CREATE INDEX IF NOT EXISTS task_runs ON runs(task_id,trigger_seq)")
    db.execute("CREATE INDEX IF NOT EXISTS task_events ON events(task_id,seq)")
    db.execute("CREATE INDEX IF NOT EXISTS room_tasks ON tasks(thread,first_seq)")


def context(db, job, *, messages_only=False):
    """Keep the dispatch last. Private tool events must not displace prompt messages."""
    # A terminal state today is insufficient: the final event must also
    # predate submission. Unassigned history came from the single-root demo.
    rows = db.execute("""
        SELECT seq,payload,1 AS current_task FROM events
        WHERE task_id=:task_id AND thread=:thread AND seq<=:trigger_seq
          AND (json_extract(payload,'$.type') IN ('message','assignment')
              OR (:tools AND json_extract(payload,'$.type') IN ('engineering','file','mcp')))
        UNION ALL
        SELECT e.seq,e.payload,0 FROM events e LEFT JOIN tasks t ON t.id=e.task_id
        WHERE e.thread=:thread AND e.seq<:first_seq
          AND NOT EXISTS (SELECT 1 FROM events WHERE seq=:first_seq
                          AND json_extract(payload,'$.type')='assignment')
          AND json_extract(e.payload,'$.type')='message'
          AND ((e.task_id IS NULL AND :root=:legacy_root) OR (
              t.thread=:thread AND t.root=:root
              AND (SELECT state FROM runs WHERE task_id=t.id ORDER BY trigger_seq DESC LIMIT 1)
                  IN ('done','stopped','failed','review')
              AND NOT EXISTS (SELECT 1 FROM events WHERE task_id=t.id AND seq>=:first_seq)
          ))
        ORDER BY seq DESC LIMIT 30""", dict(job, legacy_root=str(ROOT), tools=not messages_only)).fetchall()
    events = []
    for row in reversed(rows):
        event = json.loads(row["payload"])
        event["current_task"] = bool(row["current_task"])
        if event["type"] == "assignment":
            event["type"] = "message"
        events.append(event)
    return events
