"""Freeze group and project memory at run creation."""
import json
from . import context, memory


def prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS run_memory(
        run_id TEXT PRIMARY KEY, snapshot TEXT)""")
    # A NULL snapshot seals an empty selection, including runs predating memory.
    if db.execute("PRAGMA table_info(runs)").fetchone():
        db.execute("""INSERT INTO run_memory(run_id)
                      SELECT id FROM runs WHERE NOT EXISTS
                      (SELECT 1 FROM run_memory WHERE run_id=runs.id)""")


def capture(db, run_id, *, read_group, read_project):
    """Freeze permitted records in the caller's run insertion transaction."""
    row = db.execute("""
        SELECT t.root,t.thread,e.payload
        FROM runs r JOIN tasks t ON t.id=r.task_id
        LEFT JOIN events e ON e.seq=r.trigger_seq
        WHERE r.id=? AND NOT EXISTS (SELECT 1 FROM run_memory WHERE run_id=r.id)
        """, (run_id,)).fetchone()
    if row is None:
        return

    root, thread, payload = row
    group = memory.entries(db, root, thread=thread) if read_group and thread else []
    project = memory.entries(db, root) if read_project else []
    snapshot = None
    if group or project:
        try:
            event = json.loads(payload or "{}")
        except json.JSONDecodeError:
            event = {}
        query = event.get("text") if isinstance(event, dict) else None
        selected = context.select_memory(group, project, query if isinstance(query, str) else "")
        if selected["group"] or selected["project"]:
            snapshot = json.dumps(selected, ensure_ascii=False, separators=(",", ":"))
    db.execute("INSERT INTO run_memory(run_id,snapshot) VALUES (?,?)", (run_id, snapshot))


def load(db, run_id) -> dict:
    row = db.execute("SELECT snapshot FROM run_memory WHERE run_id=?", (run_id,)).fetchone()
    return json.loads(row[0]) if row and row[0] else {"group": [], "project": []}
