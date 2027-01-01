"""Host test receipts and explicit, versioned human acceptance."""
from contextlib import contextmanager, nullcontext
import json
from os.path import normcase, realpath
from pathlib import Path
from uuid import uuid4

from . import tasks
from .engineering import FILE, revision, verified
from .project import locked_file, locked_files


def late_report(scheduler, report):
    """Correlate an expired tool reply for diagnostics without completing any run."""
    with scheduler.tx() as db:
        row = db.execute("""SELECT e.thread,e.payload FROM events e
            WHERE e.run_id=? AND e.task_id=? AND json_extract(e.payload,'$.type')='engineering'
              AND json_extract(e.payload,'$.name')='run_tests'
              AND json_extract(e.payload,'$.state')='timeout'
              AND json_extract(e.payload,'$.call_id')=?""",
            (report["run_id"],report["task_id"],report["call_id"])).fetchone()
        if not row:
            return False
        expired = json.loads(row["payload"])
        if any(expired.get(k)!=report.get(k) for k in ("revision","path")):
            return False
        if db.execute("""SELECT 1 FROM events WHERE run_id=?
                         AND json_extract(payload,'$.type')='late_report'
                         AND json_extract(payload,'$.call_id')=?""",
                      (report["run_id"],report["call_id"])).fetchone():
            return False
        tasks.append(db,row["thread"],report["task_id"],report["run_id"],
                     dict(type="late_report",generation=expired["generation"],call_id=report["call_id"],
                          revision=expired["revision"],exit_code=report["exit_code"],accepted=False))
        return True


def completed_test(db, key, filename):
    """A completed host test may have failed. Never substitute an earlier receipt."""
    row = db.execute("""SELECT e.payload,r.id,r.state,p.generation FROM events e
                        JOIN runs r ON r.id=e.run_id AND r.task_id=e.task_id
                        JOIN run_policy p ON p.run_id=r.id
                        WHERE e.task_id=? AND json_extract(e.payload,'$.type')='engineering'
                          AND json_extract(e.payload,'$.name')='run_tests'
                        ORDER BY e.seq DESC LIMIT 1""", (key,)).fetchone()
    if not row or row["state"] != "done":
        return None
    report = json.loads(row["payload"])
    if (report.get("task_id") != key or report.get("run_id") != row["id"]
            or report.get("generation") != row["generation"] or not report.get("call_id")
            or report.get("complete") is not True or report.get("source") != "run_tests"
            or report.get("path") != filename or not report.get("revision")
            or type(report.get("exit_code")) is not int or report.get("error")
            or report.get("state") or report.get("truncated")):
        return None
    return report


def verified_receipt(db, key, filename, expected):
    report = completed_test(db, key, filename)
    return report if verified(report, filename, expected) else None


def release(scheduler, key):
    """Issue at most one release-ready event per project, path and tested revision."""
    with scheduler.tx() as db:
        target = db.execute("""SELECT t.root,t.thread,x.filename FROM tasks t
                               LEFT JOIN task_targets x ON x.task_id=t.id WHERE t.id=?""",(key,)).fetchone()
    if not target:
        return False
    filename = target["filename"] or FILE
    root = Path(target["root"])
    # Never wait for a file inside the scheduler's writer transaction.
    with locked_file(root,filename,write=False) as path, scheduler.tx() as db:
        current = revision(path.read_bytes())
        report = verified_receipt(db, key, filename, current)
        if report is None:
            return False
        inserted = db.execute("""INSERT OR IGNORE INTO released_versions VALUES(?,?,?,?,?)""",
                              (normcase(realpath(root)),normcase(realpath(path)),current,key,report["call_id"]))
        if not inserted.rowcount:
            return False
        tasks.append(db,target["thread"],key,report["run_id"],dict(type="release_ready",path=filename,
                     revision=current,call_id=report["call_id"],generation=report["generation"]))
        return True


def prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS deliveries(
        id TEXT PRIMARY KEY, thread TEXT NOT NULL, work_id TEXT NOT NULL, source TEXT UNIQUE NOT NULL,
        version INTEGER NOT NULL, replaces TEXT UNIQUE, root TEXT NOT NULL, author TEXT NOT NULL,
        text TEXT NOT NULL, evidence TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
        note TEXT, decided_by TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP, decided_at TEXT,
        UNIQUE(thread,work_id,version))""")
    db.execute("""CREATE TABLE IF NOT EXISTS delivery_rework(
        source TEXT PRIMARY KEY NOT NULL, rework_of TEXT NOT NULL REFERENCES deliveries(id))""")


def _version(row):
    return dict(row, evidence=json.loads(row["evidence"]))


def _check_binding(db, source, replaces):
    row = db.execute("SELECT rework_of FROM delivery_rework WHERE source=?", (source,)).fetchone()
    if (row and row["rework_of"]) != replaces:
        raise tasks.Conflict("返工版本必须与创建任务时的绑定一致。")


def _same_root(left, right):
    # Chat stores abspath, Planner stores realpath (expanded short names on Windows).
    return left == str(right) or normcase(realpath(left)) == normcase(realpath(right))


def bind_rework(db, source, thread, root, rework_of, *, replay=False):
    """Bind before insertion in the admission transaction. Return the stored note or "" on both paths."""
    if replay or rework_of is None:
        _check_binding(db, source, rework_of)
    if rework_of is None:
        return ""
    if not isinstance(rework_of, str) or not rework_of.strip():
        raise tasks.Conflict("请指定退回版本编号。")
    if replay:
        # A retry can arrive after a successor was submitted or accepted.
        prior = db.execute("""SELECT root,note FROM deliveries WHERE id=? AND thread=?
                              AND state='rejected'""", (rework_of, thread)).fetchone()
    else:
        if db.execute("""SELECT 1 FROM tasks WHERE id=?1 UNION ALL SELECT 1 FROM plans WHERE id=?1
                         UNION ALL SELECT 1 FROM delivery_rework WHERE source=?1
                         UNION ALL SELECT 1 FROM deliveries WHERE source=?1""", (source,)).fetchone():
            raise tasks.Conflict("只能在创建新任务时绑定退回版本。")
        prior = _current(db, thread, rework_of, "rejected")
    if not prior or not _same_root(prior["root"], root):
        raise tasks.Conflict("返工必须属于原群和原工程。")
    if not replay:
        db.execute("INSERT INTO delivery_rework(source,rework_of) VALUES(?,?)", (source, rework_of))
    return prior["note"]


def _check_scope(prior, result):
    if (not _same_root(prior["root"], result["root"]) or
            {p["path"] for p in prior["evidence"]} != {p["path"] for p in result["evidence"]}):
        raise tasks.Conflict("修订必须属于同一工程并覆盖原验收文件。")


def _check_lineage(db, item):
    # Older databases can contain revisions submitted without a host binding.
    while True:
        _check_binding(db, item["source"], item["replaces"])
        if item["replaces"] is None:
            if item["version"] != 1 or item["source"] != item["work_id"]:
                raise tasks.Conflict("成果首版与来源不符。")
            return
        row = db.execute("""SELECT * FROM deliveries WHERE id=? AND thread=? AND work_id=?
                            AND version=? AND state='rejected'""",
                         (item["replaces"], item["thread"], item["work_id"], item["version"] - 1)).fetchone()
        if not row:
            raise tasks.Conflict("成果与原退回版本不符。")
        prior = _version(row)
        _check_scope(prior, item)
        item = prior


def _current(db, thread, key, state):
    row = db.execute("""SELECT * FROM deliveries d WHERE thread=? AND id=? AND state=?
                        AND NOT EXISTS (SELECT 1 FROM deliveries WHERE replaces=d.id)
                        AND NOT EXISTS (SELECT 1 FROM deliveries WHERE thread=d.thread
                                        AND work_id=d.work_id AND version>d.version)""",
                     (thread, key, state)).fetchone()
    if not row:
        raise tasks.Conflict("成果不属于当前群、已处理或已有更新版本。")
    item = _version(row)
    _check_lineage(db, item)
    return item


def _event(db, key):
    item = _version(db.execute("SELECT * FROM deliveries WHERE id=?", (key,)).fetchone())
    tasks.append(db, item["thread"], item["source"], None,
                 dict(type="delivery", delivery_id=key, work_id=item["work_id"],
                      version=item["version"], state=item["state"], note=item["note"],
                      decided_by=item["decided_by"]))
    return item


@contextmanager
def _check_files(result):
    # Never wait for a project lock while holding the SQLite writer. Keep all
    # file locks through the commit so a concurrent edit cannot split a review.
    proofs = result["evidence"]
    names = [p["path"] for p in proofs]
    locks = locked_files(result["root"], names, write=False) if names else nullcontext(())
    with locks as paths:
        for path, proof in zip(paths, proofs, strict=True):
            if revision(path.read_bytes()) != proof["revision"]:
                raise tasks.Conflict(f"{proof['path']} 已变化，请重新测试后提交。")
        yield


class Acceptance:
    """Submit completed work explicitly. Only the latest reviewed version can be signed off."""
    def __init__(self, scheduler):
        self.q = scheduler

    def pending(self, thread):
        with self.q.tx() as db:
            return [_version(r) for r in db.execute(
                "SELECT * FROM deliveries WHERE thread=? AND state='pending' ORDER BY rowid", (thread,))]

    def history(self, thread, work_id):
        with self.q.tx() as db:
            return [_version(r) for r in db.execute(
                "SELECT * FROM deliveries WHERE thread=? AND work_id=? ORDER BY version DESC",
                (thread, work_id))]

    @staticmethod
    def _existing(db, thread, source, replaces):
        row = db.execute("SELECT * FROM deliveries WHERE source=?", (source,)).fetchone()
        if row:
            if row["thread"] != thread or row["replaces"] != replaces:
                raise tasks.Conflict("此项执行结果已提交。")
            item = _version(row)
            _check_lineage(db, item)
            return item
        _check_binding(db, source, replaces)

    def submit(self, thread, source, *, replaces=None):
        from .results import collect
        with self.q.tx() as db:
            old = self._existing(db, thread, source, replaces)
            if old:
                return old
            result = collect(db, thread, source)
        with _check_files(result), self.q.tx() as db:
            old = self._existing(db, thread, source, replaces)
            if old:
                return old
            if collect(db, thread, source) != result:
                raise tasks.Conflict("任务或测试回执已更新。")
            work, number = source, 1
            if replaces is not None:
                prior = _current(db, thread, replaces, "rejected")
                _check_scope(prior, result)
                work, number = prior["work_id"], prior["version"] + 1
            key = uuid4().hex
            db.execute("""INSERT INTO deliveries(id,thread,work_id,source,version,replaces,
                          root,author,text,evidence) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                       (key, thread, work, source, number, replaces, result["root"], result["author"],
                        result["text"], json.dumps(result["evidence"], ensure_ascii=False)))
            return _event(db, key)

    def decide(self, thread, key, decision, *, note=""):
        import demo
        from .results import collect
        if decision not in ("approve", "reject"):
            raise ValueError("请明确选择签收或退回。")
        if not isinstance(note, str) or len(note.strip()) > 600 or (decision == "reject" and not note.strip()):
            raise ValueError("退回时请填写修改意见，最多 600 个字符。")
        with self.q.tx() as db:
            item = _current(db, thread, key, "pending")
        approve = decision == "approve"
        with (_check_files(item) if approve else nullcontext()), self.q.tx() as db:
            item = _current(db, thread, key, "pending")
            if approve:
                result = collect(db, thread, item["source"])
                if any(item[k] != v for k, v in result.items()):
                    raise tasks.Conflict("成果或验收依据已变化。")
            db.execute("""UPDATE deliveries SET state=?,note=?,decided_by=?,decided_at=CURRENT_TIMESTAMP
                          WHERE id=?""",
                       ("accepted" if approve else "rejected", note.strip(), demo.USER, key))
            return _event(db, key)
