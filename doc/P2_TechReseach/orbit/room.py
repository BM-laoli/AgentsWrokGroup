"""Read-only room projection. One consistent snapshot per poll, no open DB during network I/O."""
import json
import sqlite3

from .recovery import open_existing
from .tasks import ACTIVE


def snapshot(path, thread, after=0):
    with open_existing(path) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        events = [
            dict(json.loads(row["payload"]), seq=row["seq"], task_id=row["task_id"],
                 run_id=row["run_id"], number=row["first_seq"])
            for row in db.execute("""
                SELECT e.*,t.first_seq FROM events e LEFT JOIN tasks t ON t.id=e.task_id
                WHERE e.thread=? AND e.seq>? ORDER BY e.seq""", (thread, after))
        ]
        active = []
        for row in db.execute(f"""
            SELECT t.id AS task_id,t.first_seq AS number,r.id AS run_id,r.agent,r.state,
                   e.payload, p.dependency,
                   CASE WHEN r.state='waiting_lock' THEN (
                       SELECT json_extract(w.payload,'$.path') FROM events w
                       WHERE w.task_id=t.id AND w.run_id=r.id
                         AND json_extract(w.payload,'$.state') IN ('waiting_read','waiting_write')
                       ORDER BY w.seq DESC LIMIT 1
                   ) END AS lock_path
            FROM tasks t JOIN runs r ON t.id=r.task_id
                   JOIN events e ON e.seq=t.first_seq
                   LEFT JOIN run_policy p ON p.run_id=r.id
            WHERE t.thread=? AND r.state IN {ACTIVE}
            ORDER BY CASE r.state WHEN 'running' THEN 0 WHEN 'stopping' THEN 0
                     WHEN 'queued' THEN 1 ELSE 2 END, p.ready_seq,r.trigger_seq""", (thread,)):
            task = dict(row)
            first = json.loads(task.pop("payload"))
            task["title"] = first["text"][:60]
            # A refresh may resume after the original wait event. Show the
            # resource even then, without leaking another task's lock owner.
            dependency, path = task.pop("dependency"), task.pop("lock_path")
            if task["state"] == "waiting_dependency" and dependency:
                task["dependency"] = dependency
                task["title"] = f"[{dependency}] " + task["title"]
            if path:
                task["lock_path"] = path
                task["title"] = f"[{path}] " + task["title"]
            if "plan_id" in first:
                task["plan_id"] = first["plan_id"]
                task["node_id"] = first["node_id"]
            active.append(task)
        return events, active


def watch(scheduler, thread, after=0):
    previous = None
    while True:
        events, active = snapshot(scheduler.store.path, thread, after)
        if events:
            after = events[-1]["seq"]
            yield from events
        if previous != active:
            yield dict(type="tasks", active=active)
            previous = active
        if not active:
            yield dict(type="done")
            return
        if scheduler.stopping.wait(.2):
            return
