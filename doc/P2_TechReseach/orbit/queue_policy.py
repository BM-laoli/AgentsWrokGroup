"""Ready order and admission. All mutations run in the scheduler's write transaction."""
from math import isfinite

from .agent import ModelError
from .tasks import WAITING

MAX_CAPACITY = 32
MAX_OVERTAKES = 3


class RetryableError(ModelError):
    """An adapter can explicitly request a delayed retry of a model call."""

    def __init__(self, message, delay=30):
        if type(delay) not in (int, float) or not isfinite(delay) or delay <= 0:
            raise ValueError("退避时间必须是有限正数。")
        self.delay = delay
        super().__init__(message)


def check_capacity(count):
    if type(count) is not int or not 1 <= count <= MAX_CAPACITY:
        raise ValueError(f"并发上限必须是 1 至 {MAX_CAPACITY} 的整数。")


def full(db, agent, limit):
    if limit is None:
        return False
    return db.execute(f"SELECT COUNT(*) FROM runs WHERE agent=? AND state IN {WAITING}",
                      (agent,)).fetchone()[0] >= limit


def enqueue(db, run_id, key, agent, seq, priority=0, dependency=None, reply_from=None, *, initial_budget=None):
    state = "waiting_dependency" if dependency else "queued"
    db.execute("""INSERT INTO runs(id,task_id,agent,trigger_seq,state)
                  VALUES (?,?,?,?,?)""", (run_id, key, agent, seq, state))
    db.execute("""INSERT INTO run_policy(run_id,priority,dependency,reply_from,initial_budget)
                  VALUES (?,?,?,?,?)""", (run_id, priority, dependency, reply_from, initial_budget))
    if state == "queued":
        _ready(db, run_id)


def _ready(db, run_id):
    # Keep old sequence numbers on finished runs. No dependence on wall time
    # or the message sequence (which is the context boundary, not FIFO order).
    db.execute("""UPDATE run_policy SET ready_seq=(SELECT COALESCE(MAX(ready_seq),0)+1
                  FROM run_policy), overtaken=0, retry_at=NULL WHERE run_id=?""", (run_id,))


def resume(db, run_id, expected):
    row = db.execute("""UPDATE runs SET state='queued' WHERE id=? AND state=?
                        RETURNING agent""", (run_id, expected)).fetchone()
    if row:
        _ready(db, run_id)
        return row[0]


def due(db, name, now):
    rows = db.execute("""SELECT r.id FROM runs r JOIN run_policy p ON p.run_id=r.id
                         WHERE r.state='backoff' AND r.agent=? AND p.retry_at<=?
                         ORDER BY p.retry_at,p.ready_seq""", (name, now)).fetchall()
    for row in rows:
        resume(db, row[0], "backoff")


def take(db, name):
    # Protect every older, lower-priority entry passed by the actual winner.
    # Among protected entries the oldest goes first, even across priority tiers.
    row = db.execute("""SELECT p.run_id,p.ready_seq,p.priority FROM runs r
                        JOIN run_policy p ON p.run_id=r.id
                        WHERE r.agent=? AND r.state='queued'
                        ORDER BY CASE WHEN p.overtaken>=? THEN 0 ELSE 1 END,
                                 CASE WHEN p.overtaken<? THEN p.priority END DESC,
                                 p.ready_seq LIMIT 1""",
                     (name, MAX_OVERTAKES, MAX_OVERTAKES)).fetchone()
    if row:
        db.execute("""UPDATE run_policy SET overtaken=overtaken+1
                      WHERE ready_seq<? AND priority<? AND run_id IN
                      (SELECT id FROM runs WHERE agent=? AND state='queued')""",
                   (row["ready_seq"], row["priority"], name))
        db.execute("UPDATE runs SET state='running' WHERE id=?", (row["run_id"],))
        db.execute("UPDATE run_policy SET generation=generation+1 WHERE run_id=?", (row["run_id"],))
        return row["run_id"]
