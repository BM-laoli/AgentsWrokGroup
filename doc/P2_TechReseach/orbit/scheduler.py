"""One local scheduler per SQLite file, with bounded workers per agent ID."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
import json
from os.path import abspath
from pathlib import Path
import sqlite3
from threading import Event, Lock, Thread, TIMEOUT_MAX
from time import time
from uuid import uuid4

import demo
from orbit import queue_policy as policy, tasks
from orbit.agent import ModelError, ReviewRequired, SuiteTimeout
from orbit.continuations import Continuations
from orbit.locks import manager
from orbit.engineering import FILE, revision
from orbit.project import locked_file, _target
from orbit.tasks import ACTIVE, Conflict, QueueFull, append
from orbit import acceptance, collaboration, routing, run_limits
from orbit import human, memory, project_memory
from orbit.planning import reassign, report
from orbit.planning.planner import Planner
from orbit.recovery import StorageError, claim_state, open_existing, storage_boundary, storage_error


JOB = """SELECT r.*, t.thread, t.first_seq, t.remaining, t.root,
                (SELECT filename FROM task_targets WHERE task_id=t.id) AS filename,
                p.ready_seq, p.priority, p.dependency, p.reply_from, p.generation
         FROM runs r JOIN tasks t ON t.id=r.task_id JOIN run_policy p ON p.run_id=r.id"""

# A parked generator keeps its first publish callback, even when another
# worker resumes the file operation under a newer claim.
_executing = ContextVar("executing_claim")


class Scheduler:
    """Use registry keys as identities, even when member.name is shared.

    Capacity and presence are local to this service instance. The queue limit
    gates new admissions per identity, never discarding an accepted suspension.
    """

    def __init__(self, store, capacities=None, global_limit=None, *, members=None, registry=None,
                 queue_limit=None, clock=time, limits=None):
        self.store = store
        if registry is not None:
            if members is not None:
                raise ValueError("不能同时指定注册表和成员列表。")
            members = registry.members
            if capacities is None:
                capacities = registry.capacities
        profiles = (registry.profiles if registry is not None else
                    demo.REGISTRY.profiles if members is None else {})
        self.limits = limits or run_limits.Limits(profiles=profiles)
        self.limits.bind(store)
        if global_limit is not None and (type(global_limit) is not int or global_limit < 1):
            raise ValueError("全局并发上限必须为正整数。")
        self.global_limit = global_limit
        if queue_limit is not None and (type(queue_limit) is not int or queue_limit < 1):
            raise ValueError("每位成员的等待上限必须为正整数。")
        self.queue_limit = queue_limit
        self.clock = clock
        self.members = dict(demo.AGENTS if members is None else members)
        self.capacities = dict.fromkeys(self.members, 1)
        for name, count in (capacities or {}).items():
            self._check_member(name)
            policy.check_capacity(count)
            self.capacities[name] = count
        self.offline = set()
        self.continuations = Continuations()
        self.collaboration = collaboration.Collaboration(self)
        self.human = human.HumanReview(self)
        self.acceptance = acceptance.Acceptance(self)
        self.planner = Planner(self)
        self._lifecycle = Lock()
        self._writer = Lock()
        self._claim_guard = Lock()
        self._unconfirmed = {}
        self._recheck_locks = Event()
        self.stopping = Event()
        self.wake = {name: [Event() for _ in range(n)] for name, n in self.capacities.items()}
        self.workers = []
        # SQLite releases this separate process lock even on forced exit.
        with storage_boundary():
            self.owner = sqlite3.connect(str(store.path.resolve()) + ".owner", timeout=0, check_same_thread=False)
        try:
            self.owner.execute("BEGIN EXCLUSIVE")
        except sqlite3.Error as exc:
            self.owner.close()
            if getattr(exc, "sqlite_errorcode", 0) & 255 in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise Conflict("此数据库已有调度服务在运行。") from None
            raise storage_error(exc) from exc
        try:
            with self.tx() as db:
                tasks.prepare(db)
                memory.prepare(db)
                project_memory.prepare(db)
                run_limits.prepare(db)
                collaboration.prepare(db)
                human.prepare(db)
                acceptance.prepare(db)
                self.recover(db)
        except BaseException:
            self.owner.close()
            raise

    def recover(self, db):
        self._review_missing_members(db)
        rows = db.execute(JOB + """ WHERE r.state IN ('running','stopping','waiting_lock')
                                     OR (r.state='queued' AND (r.wrote=1 OR t.remaining<=0)
                                         AND NOT EXISTS (SELECT 1 FROM human_turns WHERE run_id=r.id))
                                     ORDER BY p.ready_seq""").fetchall()
        for row in rows:
            # Resolving a delegated child may already have settled its parent.
            if claim_state(db, row) != row["state"]:
                continue
            if row["state"] == "stopping":
                self.finish(db, row, "已停止接力。", "stopped")
            elif row["wrote"]:
                self._review_write(db, row)
            elif row["remaining"] <= 0:
                self.finish(db, row, "模型调用预算已耗尽。", "failed")
            elif row["state"] == "waiting_lock":
                policy.resume(db, row["id"], "waiting_lock")
            else:
                db.execute("UPDATE runs SET state='queued' WHERE id=?", (row["id"],))

    def _review_missing_members(self, db):
        # A stable ID absent at startup has no worker. Include the original
        # branch assignee and both ends of a pending question/delegation.
        owners = db.execute(f"""SELECT r.id, r.agent, j.agent_id, parent.agent,
                CASE WHEN r.trigger_seq=t.first_seq THEN p.reply_from END
            FROM runs r JOIN tasks t ON t.id=r.task_id JOIN run_policy p ON p.run_id=r.id
            LEFT JOIN plan_jobs j ON j.task_id=r.task_id
            LEFT JOIN delegated d ON d.child=r.task_id
            LEFT JOIN runs parent ON parent.id=d.parent_run
            WHERE r.state IN {ACTIVE} AND r.state!='stopping'
            ORDER BY r.rowid""").fetchall()
        for run_id, *members in owners:
            missing = next((m for m in members if m is not None and m not in self.members), None)
            if missing is None:
                continue
            row = db.execute(JOB + f" WHERE r.id=? AND r.state IN {ACTIVE}", (run_id,)).fetchone()
            if row is None:
                continue
            reason = f"重启后成员 {missing} 未注册，任务已转为待复核。"
            if row["wrote"]:
                self._review_write(db, row, reason)
            else:
                self.finish(db, row, reason, "review")

    def _review_write(self, db, row, reason=""):
        # A previous edit may have reached disk despite a missing tool receipt.
        # Never repeat a mutation or claim the entire task finished.
        latest = db.execute("""SELECT payload FROM events WHERE run_id=? AND
                             (json_extract(payload,'$.type')='write_intent' OR
                              json_extract(payload,'$.action') IN ('write_file','edit_file'))
                             ORDER BY seq DESC LIMIT 1""", (row["id"],)).fetchone()
        event = json.loads(latest[0]) if latest else {}
        message = "写入阶段中断，请核对工程版本后再继续。"
        # The host binding is authoritative. A missing/mismatched intent must
        # never redirect the recovery scan to another file or trigger a replay.
        filename = row["filename"] or FILE
        if event.get("type") == "write_intent" and event.get("path") == filename:
            try:
                with locked_file(Path(row["root"]), filename, write=False, timeout=1) as path:
                    actual = revision(path.read_bytes())
            except (OSError, ValueError):
                actual = None
            confirmed = actual is not None and actual == event.get("expected")
            append(db, row["thread"], row["task_id"], row["id"],
                   dict(type="write_recovered", path=filename, expected=event.get("expected"),
                        revision=actual, confirmed=confirmed))
            if confirmed:
                message = f"已核对 {filename} 的内容与预期版本 {actual} 一致，未重复写入。请确认剩余工作。"
        self.finish(db, row, reason + message, "review")

    @contextmanager
    def tx(self):
        # One SQLite writer. Queue competing local workers before opening DB
        # connections instead of running many simultaneous SQLite busy waits.
        with self._writer, open_existing(self.store.path) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            yield db

    def _check_member(self, name):
        if name not in self.members:
            raise ValueError("请指定已注册成员。")

    def _spawn(self, name, signal):
        t = Thread(target=self.worker, args=(name, signal), daemon=True)
        self.workers.append(t)
        t.start()

    def start(self):
        with self._lifecycle:
            if self.workers or self.stopping.is_set():
                return
            for name, signals in self.wake.items():
                for signal in signals:
                    self._spawn(name, signal)

    def reload_agents(self, path):
        """Apply a validated local roster without restarting the scheduler."""
        from .reload import reload_agents
        return reload_agents(self, path)

    def set_capacity(self, name, count):
        self._check_member(name)
        policy.check_capacity(count)
        # Serialize changes with claim. Shrinking retains idle workers for reuse.
        with self._lifecycle:
            with self._writer:
                self.capacities[name] = count
            while len(self.wake[name]) < count:
                signal = Event()
                self.wake[name].append(signal)
                if self.workers and not self.stopping.is_set():
                    self._spawn(name, signal)
        self.notify(name)

    def set_online(self, name, online):
        self._check_member(name)
        if type(online) is not bool:
            raise ValueError("上线状态必须为布尔值。")
        # Serialize with claims and reconnects until the old tickets are gone.
        # Cancelling a ticket can wake another worker and needs the writer free.
        with self._claim_guard:
            previous = self.offline.copy()
            try:
                with self.tx() as db:
                    if online:
                        self.offline.discard(name)
                    else:
                        self.offline.add(name)
                    reassign.rebalance(db, self)
            except BaseException:
                self.offline = previous
                raise
            if not online and self.continuations.defer(name):
                self.lock_ready(None)
        self.notify_all()

    def notify(self, name):
        for signal in self.wake[name]:
            signal.set()

    def notify_all(self):
        for name in self.wake:
            self.notify(name)

    def close(self):
        with self._lifecycle:
            self.stopping.set()
        self.notify_all()
        for t in self.workers:
            t.join()
        self.continuations.close()
        self.owner.close()

    def active(self, thread=None):
        with open_existing(self.store.path) as db:
            row = db.execute(f"""SELECT r.task_id FROM runs r JOIN tasks t ON t.id=r.task_id
                                WHERE r.state IN {ACTIVE}
                                AND (? IS NULL OR t.thread=?) LIMIT 1""", (thread, thread)).fetchone()
            return row and row[0]

    def _enqueue(self, db, run_id, key, agent, seq, *args, **kwargs):
        """Freeze context in the same transaction as each new run, never on resume."""
        policy.enqueue(db, run_id, key, agent, seq, *args, **kwargs)
        member = self.members[agent]
        project_memory.capture(db, run_id, read_group=member.read_group_memory,
                               read_project=member.read_project_memory)

    def submit(self, key, thread, at, text, *, root=demo.ROOT, budget=demo.MAX_CALLS,
               priority=0, dependency=None, wait_for_reply=None, filename=FILE, rework_of=None):
        """Higher priorities go first. A dependency is released by dependency_ready.

        If the first turn addresses wait_for_reply, keep its question on the
        stream for an external responder. Ordinary handoffs still spawn a run.
        """
        root = abspath(root)
        if filename != FILE:
            _target(root, filename, False)
        self._check_member(at)
        if type(priority) is not int or not -(2**63) <= priority < 2**63:
            raise ValueError("优先级必须是 64 位整数。")
        if type(budget) is not int or not 1 <= budget < 2**63:
            raise ValueError("请指定已注册成员和正整数调用预算。")
        if dependency is not None and (not isinstance(dependency, str) or not dependency.strip()):
            raise ValueError("请指定非空依赖标识。")
        if wait_for_reply is not None:
            self._check_member(wait_for_reply)
            if wait_for_reply == at:
                raise ValueError("不能等待自己回信。")
        with self.tx() as db:
            old = db.execute("""SELECT t.thread,t.root,e.payload,p.priority,p.dependency,p.reply_from,p.initial_budget,
                                (SELECT filename FROM task_targets WHERE task_id=t.id) AS filename
                                FROM tasks t JOIN events e ON e.seq=t.first_seq
                                JOIN run_policy p ON p.run_id=e.run_id WHERE t.id=?""", (key,)).fetchone()
            thread = thread or (old["thread"] if old else uuid4().hex)
            note = acceptance.bind_rework(db, key, thread, root, rework_of, replay=old is not None)
            if note:
                text += "\n用户退回意见\n" + note
            event = next(demo.handoff(demo.USER, at, text))
            if old:
                if ((thread and thread != old["thread"]) or root != old["root"]
                        or old["initial_budget"] not in (None, budget)
                        or filename != (old["filename"] or FILE)
                        or (priority, dependency, wait_for_reply) !=
                        (old["priority"], old["dependency"], old["reply_from"])
                        or json.loads(old["payload"]) != event):
                    raise Conflict("请求编号已被其他消息使用。")
                # The preceding commit may have lost its acknowledgement and
                # wakeup. The current recipient can already be a successor.
                self.notify_all()
                return old["thread"]
            if db.execute("SELECT 1 FROM plans WHERE id=?", (key,)).fetchone():
                raise Conflict("请求编号已被分工使用。")
            group = routing.group(db, thread)
            if group:
                collaboration.check_root(group, root)
                routing.resolve(db, thread, {"id": at})
                if wait_for_reply:
                    routing.resolve(db, thread, {"id": wait_for_reply})
            if policy.full(db, at, self.queue_limit):
                raise QueueFull("等待队列已满，请稍后重试。")
            run_id = uuid4().hex
            seq = append(db, thread, key, run_id, event)
            db.execute("""INSERT INTO tasks(id,thread,first_seq,remaining,root)
                          VALUES (?,?,?,?,?)""", (key, thread, seq, budget, root))
            if filename != FILE:
                db.execute("INSERT INTO task_targets VALUES(?,?)", (key, filename))
            self._enqueue(db, run_id, key, at, seq, priority, dependency, wait_for_reply,
                          initial_budget=budget)
        self.notify(at)
        return thread

    def claim(self, name):
        while True:
            job = self._claim(name)
            if job is None or job["state"] == "running":
                return job
            # A revoked job may have a lock reservation. Its release can wake
            # another run and must happen outside the writer transaction.
            self.continuations.cancel(job["id"])
            self.notify_all()

    def _claim(self, name):
        # A lost COMMIT acknowledgement must not strand a running slot. Serialize
        # the transition from SQLite to the worker so a rolled-back generation
        # cannot be reissued before the next claimant checks it. No execution
        # or tool operation runs under this guard.
        with self._claim_guard:
            if self._recheck_locks.is_set():
                self._recheck_locks.clear()
                try:
                    self._resume_locks()
                except StorageError:
                    self._recheck_locks.set()
                    raise
            job = self._unconfirmed.get(name)
            try:
                with self.tx() as db:
                    if job is None or claim_state(db, job) not in (job["state"], "stopping"):
                        job = self._take(db, name)
            except StorageError:
                if job is not None:
                    self._unconfirmed[name] = job
                raise
            self._unconfirmed.pop(name, None)
            return job

    def _take(self, db, name):
        self._check_delegates(db, name)
        policy.due(db, name, self.clock())
        if not self.limits.available(db, name, self.clock()) or name in self.offline:
            return None
        used = db.execute("""SELECT COUNT(*) FROM runs WHERE agent=?
                             AND state IN ('running','stopping')""", (name,)).fetchone()[0]
        if used >= self.capacities[name]:
            return None
        if self.global_limit is not None:
            total = db.execute("""SELECT COUNT(*) FROM runs
                                  WHERE state IN ('running','stopping')""").fetchone()[0]
            if total >= self.global_limit:
                return None
        run_id = policy.take(db, name)
        if run_id:
            job = db.execute(JOB + " WHERE r.id=?", (run_id,)).fetchone()
            reason = collaboration.check(db, job, claim=True)
            if reason:
                self.finish(db, job, reason, "failed")
                return dict(job, state="failed")
            return job

    def finish(self, db, row, message, state):
        human.discard_turn(db, row["id"])
        append(db, row["thread"], row["task_id"], row["id"], dict(type="error", message=message))
        db.execute("UPDATE runs SET state=? WHERE id=?", (state, row["id"]))
        self.collaboration.finish(db, row, state, message)
        parent = db.execute(JOB + """ JOIN delegated d ON d.parent_run=r.id
                         WHERE d.child=? AND r.state='waiting_reply'""", (row["task_id"],)).fetchone()
        if parent:
            self.finish(db, parent, "委派任务未完成，请核对后继续。", "review")

    def _stop_run(self, db, row, reason):
        if row["state"] in ("running", "stopping"):
            db.execute("UPDATE runs SET state='stopping' WHERE id=?", (row["id"],))
            return False
        self.finish(db, row, reason, "stopped")
        return True

    def revoke_members(self, db, thread, removed):
        """Fence old work in the roster transaction, even without a routing message."""
        rows = db.execute(JOB + f"""
            LEFT JOIN plan_jobs j ON j.task_id=r.task_id
            LEFT JOIN delegated d ON d.child=r.task_id
            LEFT JOIN runs parent ON parent.id=d.parent_run
            WHERE t.thread=? AND r.state IN {ACTIVE}
              AND EXISTS (SELECT 1 FROM json_each(?)
                          WHERE value IN (r.agent, p.reply_from, j.agent_id, parent.agent))""",
            (thread, json.dumps(sorted(removed)))).fetchall()
        cancelled = []
        for row in rows:
            # Finishing a delegated child can also settle its waiting parent.
            if claim_state(db, row) == row["state"] and self._stop_run(db, row, "成员已移出本群。"):
                cancelled.append(row["id"])
        return cancelled

    def stop(self, key):
        cancelled = []
        with self.tx() as db:
            row = db.execute(JOB + f" WHERE r.task_id=? AND r.state IN {ACTIVE}",
                             (key,)).fetchone()
            if not row:
                human.cancel_rejected(db, key)
                plan = db.execute("""SELECT 1 FROM plans WHERE id=? AND state IN ('waiting','blocked','review')""",
                                  (key,)).fetchone()
            elif not self._stop_run(db, row, "已停止接力。"):
                return
            else:
                cancelled.append(row["id"])
                # Settle the parent first, so stopping its child cannot turn
                # this deliberate cancellation into a failed delegation.
                child = db.execute(JOB + f""" JOIN delegated d ON d.child=r.task_id
                    WHERE d.parent_run=? AND r.state IN {ACTIVE}""", (row["id"],)).fetchone()
                if child and self._stop_run(db, child, "父任务已停止。"):
                    cancelled.append(child["id"])
        if not row:
            if plan:
                self.collaboration.cancel(key)
            return
        # Releasing a reservation can wake an unrelated file waiter.
        for run_id in cancelled:
            self.continuations.cancel(run_id)
        self.notify_all()

    def lock_ready(self, run_id):
        try:
            self._resume_locks(run_id)
        except StorageError:
            # The lock manager sends a single notification. Retry from the
            # workers with their normal storage backoff, never from the writer.
            self._recheck_locks.set()
            self.notify_all()

    def _resume_locks(self, run_id=None):
        with self.tx() as db:
            names = {policy.resume(db, key, "waiting_lock")
                     for key in self.continuations.ready(run_id)}
        for name in names - {None}:
            self.notify(name)

    def dependency_ready(self, key, dependency):
        """Signal the named prerequisite of this task once."""
        with self.tx() as db:
            row = db.execute(JOB + """ WHERE r.task_id=? AND p.dependency=?
                                      AND r.state='waiting_dependency'""", (key, dependency)).fetchone()
            if not row:
                return False
            policy.resume(db, row["id"], "waiting_dependency")
        self.notify(row["agent"])
        return True

    def delegate(self, run_id, child, *, filename=FILE, budget=5):
        """Turn the pending question into a single local child, reserving root budget."""
        if type(budget) is not int or not 1 <= budget < 2**63:
            raise ValueError("请指定正整数子任务预算。")
        with self.tx() as db:
            # A committed delegation already debited the parent's balance.
            # Reconcile it before checking that balance or admitting fresh work.
            old = db.execute("""SELECT d.child,r.id,r.agent,f.filename,p.initial_budget
                FROM delegated d JOIN tasks t ON t.id=d.child
                JOIN runs r ON r.task_id=t.id AND r.trigger_seq=t.first_seq
                JOIN run_policy p ON p.run_id=r.id JOIN task_targets f ON f.task_id=t.id
                WHERE d.parent_run=?""", (run_id,)).fetchone()
            if old:
                if (old["child"], old["filename"], old["initial_budget"]) != (child, filename, budget):
                    raise Conflict("该问题已委派，子任务或委派参数不一致。")
                self.notify(old["agent"])
                return old["id"]
            parent = db.execute(JOB + " WHERE r.id=? AND r.state='waiting_reply'", (run_id,)).fetchone()
            if not parent or parent["remaining"] <= budget:
                raise ValueError("父任务未在等待或没有剩余预算。")
            if db.execute("SELECT 1 FROM plan_jobs WHERE task_id=?", (parent["task_id"],)).fetchone():
                raise ValueError("图内分工需要使用任务图依赖。")
            _target(parent["root"],filename,False)
            target = parent["reply_from"]
            if policy.full(db, target, self.queue_limit):
                raise QueueFull("子任务等待队列已满。")
            if db.execute("SELECT 1 FROM tasks WHERE id=? UNION SELECT 1 FROM plans WHERE id=?",
                          (child,child)).fetchone():
                raise Conflict("委派任务编号已被使用。")
            question = db.execute("""SELECT payload FROM events WHERE run_id=?
                                  AND json_extract(payload,'$.type')='message' ORDER BY seq DESC LIMIT 1""",
                                  (run_id,)).fetchone()
            new_id = uuid4().hex
            seq = append(db,parent["thread"],child,new_id,
                         dict(type="assignment",agent=parent["agent"],text=json.loads(question[0])["text"],
                              parent=parent["task_id"],node_id=target))
            db.execute("UPDATE tasks SET remaining=remaining-? WHERE id=?", (budget,parent["task_id"]))
            db.execute("INSERT INTO tasks(id,thread,first_seq,remaining,root) VALUES(?,?,?,?,?)",
                       (child,parent["thread"],seq,budget,parent["root"]))
            db.execute("INSERT INTO task_targets VALUES(?,?)", (child,filename))
            db.execute("INSERT INTO delegated(child,parent_run) VALUES(?,?)", (child,run_id))
            self._enqueue(db, new_id, child, target, seq, parent["priority"], initial_budget=budget)
        self.notify(target)
        return new_id

    def _check_delegates(self, db, name):
        rows = db.execute("""SELECT a.id,a.task_id,t.thread,b.id,b.task_id FROM delegated d
            JOIN runs a ON a.id=d.parent_run JOIN tasks t ON t.id=a.task_id JOIN runs b ON b.task_id=d.child
            WHERE d.check_at<=? AND b.agent=? AND b.state='waiting_lock' AND a.state='waiting_reply'""",
            (self.clock(),name)).fetchall()
        for owner,task,thread,waiter,child in rows:
            paths = manager.blocking_paths(waiter,owner)
            if paths:
                files = "、".join(Path(p).name for p in paths)
                append(db,thread,task,owner,dict(type="blocked",child=child,
                    message=f"{task} 等待 {child} 回信，{child} 正等待 {task} 持有的 {files}。请先提交或释放文件锁。"))
            db.execute("UPDATE delegated SET check_at=NULL WHERE child=?", (child,))

    def reply(self, run_id, sender, text):
        """Deliver an externally supplied answer to an explicit one-shot question."""
        if not isinstance(text, str) or not text.strip():
            raise ValueError("回信不能为空。")
        with self.tx() as db:
            row = db.execute(JOB + """ WHERE r.id=? AND p.reply_from=?
                                      AND r.state='waiting_reply'""", (run_id, sender)).fetchone()
            if not row:
                return False
            if db.execute("SELECT 1 FROM delegated WHERE parent_run=?", (run_id,)).fetchone():
                return False
            if routing.group(db, row["thread"]):
                routing.resolve(db, row["thread"], {"id": row["agent"]}, sender=sender)
            _, message = demo.handoff(sender, row["agent"], text)
            seq = append(db, row["thread"], row["task_id"], run_id, message)
            db.execute("UPDATE runs SET trigger_seq=? WHERE id=?", (seq, run_id))
            policy.resume(db, run_id, "waiting_reply")
        self.notify(row["agent"])
        return True

    def _deliver(self, db, job, to, body, *, repair_facts=None):
        if claim_state(db, job) != "running":
            return
        name, run_id, key, thread = job["agent"], job["id"], job["task_id"], job["thread"]
        if routing.group(db, thread):
            try:
                # The model selected a stable ID from its original roster.
                # A later display name must never take over that address.
                to = routing.resolve(db, thread, {"id": to}, sender=name)
            except routing.RoutingError as exc:
                self.finish(db, job, str(exc), "failed")
                return
        source = None
        if repair_facts and to == demo.USER:
            body, source = report.checked_summary(repair_facts, body)
        decision, message = demo.handoff(name, to, body)
        if source:
            message["summary_source"] = source
        append(db, thread, key, run_id, decision)
        parent = db.execute("""SELECT a.id,a.task_id,a.agent,a.state FROM delegated d
                               JOIN runs a ON a.id=d.parent_run WHERE d.child=?""", (key,)).fetchone()
        if parent:
            if parent["state"] != "waiting_reply" or to != parent["agent"]:
                self.finish(db, job, "委派回信与等待中的父任务不匹配。", "failed")
                return
            db.execute("UPDATE runs SET state='done' WHERE id=?", (run_id,))
            seq = append(db,thread,parent["task_id"],parent["id"],dict(message,child=key))
            db.execute("UPDATE runs SET trigger_seq=? WHERE id=?", (seq,parent["id"]))
            policy.resume(db,parent["id"],"waiting_reply")
            return to
        if to == demo.USER or collaboration.collects(db, key, to):
            state = "done"
        elif to == job["reply_from"] and job["trigger_seq"] == job["first_seq"]:
            state = "waiting_reply"
        elif to not in self.members or policy.full(db, to, self.queue_limit):
            self.finish(db, job, "接收成员未注册或等待队列已满。", "failed")
            return None
        else:
            state = "handed_off"
            if self.limits.loop(db, job, to, body):
                self.finish(db, job, self.limits.loop_message(job, to), "failed")
                return
        db.execute("UPDATE runs SET state=? WHERE id=?", (state, run_id))
        if state == "handed_off":
            next_id = uuid4().hex
            seq = append(db, thread, key, next_id, message)
            self._enqueue(db, next_id, key, to, seq, job["priority"])
            return to
        append(db, thread, key, run_id, message)
        if state == "done":
            self.collaboration.finish(db, job, state, body)

    def execute(self, job):
        run_id, key, thread, name = job["id"], job["task_id"], job["thread"], job["agent"]

        def publish(event):
            with self.tx() as db:
                claim = _executing.get()
                if claim["id"] != run_id:
                    raise ModelError("执行代次已失效。")
                state = claim_state(db, claim)
                if state != "running" and (state != "stopping" or event["type"] in ("busy", "decision", "write_intent")):
                    raise ModelError("已停止接力。")
                if event["type"] in ("busy", "decision", "write_intent"):
                    reason = collaboration.check(db, claim)
                    if reason:
                        raise ModelError(reason)
                if event["type"] == "busy":
                    # Another in-flight request may have triggered a cooldown
                    # since this run was claimed. Don't debit a deferred call.
                    if not self.limits.available(db, name, self.clock()):
                        raise run_limits.CoolingDown(self.limits.deadline(name))
                    run_limits.debit(db, key)
                    debit = db.execute("""UPDATE tasks SET remaining=remaining-1
                                          WHERE id=? AND remaining>0""", (key,))
                    if not debit.rowcount:
                        raise ModelError("模型调用预算已耗尽。")
                    return
                if event.get("name")=="run_tests" and event["type"]=="engineering":
                    event = dict(event, generation=claim["generation"])
                if "agent" in event and event["agent"] != name:
                    event = dict(event, agent=name)
                if event["type"] == "decision" and approval and approval.saved:
                    # Consume the exact checkpoint before any external effect can start.
                    human.discard_turn(db, run_id)
                    approval.saved = None
                append(db, thread, key, run_id, event)
                if event["type"] == "write_intent" or (event["type"] == "decision" and event["action"] == "write_file"):
                    db.execute("UPDATE runs SET wrote=1 WHERE id=?", (run_id,))

        result = error = retry = transient = cooldown = None
        failure_state = "failed"
        token = _executing.set(job)
        try:
            with open_existing(self.store.path) as db:
                db.row_factory = sqlite3.Row
                if claim_state(db, job) not in ("running", "stopping"):
                    return
                timeline = tasks.context(db, job, messages_only=True)
                member = collaboration.scoped_member(db, job, self.members)
                approval = None
                # Planner gates fixed operations before admission. Ordinary parallel
                # branches discover the actual operation only during the turn.
                if not db.execute("""SELECT 1 FROM plan_jobs j JOIN plans p ON p.id=j.plan_id
                                     WHERE j.task_id=? AND json_type(p.request,'$.planner')='object'""",
                                  (key,)).fetchone():
                    approval = human.ChatTurn(db, job, member)
                    member = replace(member, can_propose_tools=True)
            try:
                with storage_boundary():
                    credentials = self.limits.credentials(self.store, name)
            except ValueError:
                raise ModelError("模型配置不可用，请恢复模型和 API 密钥配置后重新发起任务。") from None
            result = self.continuations.turn(job, member, timeline, credentials,
                                             publish, job["remaining"], root=Path(job["root"]), approval=approval)
        except StorageError:
            raise
        except ReviewRequired as exc:
            error, failure_state = str(exc), "review"
        except SuiteTimeout as exc:
            error = str(exc)
            with open_existing(self.store.path) as db:
                attempts = db.execute("""SELECT COUNT(*) FROM events WHERE run_id=?
                          AND json_extract(payload,'$.name')='run_tests'
                          AND json_extract(payload,'$.state')='timeout'""", (run_id,)).fetchone()[0]
            if 0 < attempts <= member.suite_retries:
                retry = 2 ** min(attempts-1, 8)
        except run_limits.CoolingDown as exc:
            cooldown, error, failure_state = exc.until, str(exc), "review"
        except run_limits.TransientError as exc:
            transient, error = exc, str(exc)
        except policy.RetryableError as exc:
            error, retry = str(exc), exc.delay
        except Exception as exc:
            error = str(exc) if isinstance(exc, ModelError) else "执行中断，请检查本地服务和配置。"
        finally:
            _executing.reset(token)
        handoff = None
        suspended = result is None and error is None
        with self.tx() as db:
            current = db.execute(JOB + " WHERE r.id=?", (run_id,)).fetchone()
            if not current or current["generation"] != job["generation"]:
                return
            is_plan = db.execute("SELECT 1 FROM plan_jobs WHERE task_id=?", (key,)).fetchone()
            # Membership and delivery status can change during a model call.
            # Persist a revoked delivery in the same transaction as its run.
            if current["state"] == "running":
                reason = collaboration.check(db, current)
                if reason:
                    error, transient, retry, cooldown = reason, None, None, None
                    suspended = False
            if current["state"] == "running" and transient is not None:
                error, retry = self.limits.retry(db, job, transient, self.clock())
            if current["state"] == "stopping":
                self.finish(db, job, "已停止接力，已执行的工具操作会保留。", "stopped")
            elif current["state"] != "running":
                return
            elif suspended:
                db.execute("UPDATE runs SET state='waiting_lock' WHERE id=?", (run_id,))
                db.execute("UPDATE delegated SET check_at=? WHERE child=?", (self.clock()+10,key))
            elif not current["wrote"] and (cooldown is not None or
                                           (retry and 0 < current["remaining"] < job["remaining"])):
                db.execute("UPDATE runs SET state='backoff' WHERE id=?", (run_id,))
                db.execute("UPDATE run_policy SET retry_at=? WHERE run_id=?",
                           (cooldown if cooldown is not None else self.clock() + retry, run_id))
            elif error is not None:
                self.finish(db, job, error, failure_state)
            elif isinstance(result, human.ChatTurn):
                result.pause(db, current)
            elif isinstance(result, dict):
                try:
                    self.collaboration.from_member(db, current, result)
                    is_plan = True
                except ValueError as exc:
                    self.finish(db, job, str(exc), "failed")
            else:
                to, body, _ = result
                # Use exactly the persisted assignment that the leader received, even after restart.
                facts = timeline[-1].get("repair_facts") if timeline else None
                handoff = self._deliver(db, job, to, body, repair_facts=facts)
        if error is not None:
            # A resumed turn can fail before consuming its saved ticket.
            self.continuations.cancel(run_id)
        if suspended:
            if current["state"] == "stopping":
                self.continuations.cancel(run_id)
            else:
                # The member could have gone offline before this tool parked.
                with self._claim_guard:
                    if name in self.offline:
                        self.continuations.defer(name)
                self.continuations.arm(run_id, lambda: self.lock_ready(run_id))
        # A released global slot can unblock any agent, even without a handoff.
        if self.global_limit is not None or is_plan or retry:
            self.notify_all()
        else:
            self.notify(name)
            if handoff:
                self.notify(handoff)

    def _retry_timeout(self, name):
        with open_existing(self.store.path) as db:
            deadline = db.execute("""SELECT MIN(due) FROM (
                SELECT p.retry_at AS due FROM runs r JOIN run_policy p ON p.run_id=r.id
                  WHERE r.agent=? AND r.state='backoff'
                UNION ALL SELECT d.check_at FROM delegated d JOIN runs b ON d.child=b.task_id
                  JOIN runs a ON a.id=d.parent_run
                  WHERE b.agent=? AND b.state='waiting_lock' AND a.state='waiting_reply')""",
                (name,name)).fetchone()[0]
        now = self.clock()
        cooldown = self.limits.deadline(name)
        if cooldown is not None:
            deadline = cooldown if deadline is None else min(cooldown, deadline)
        if deadline is not None:
            return min(TIMEOUT_MAX, max(0, deadline - now))

    def _settle_storage_failure(self, job):
        # A commit failure does not tell us whether SQLite actually committed.
        # Never undo a committed handoff or repeat the model/tool operation.
        with self.tx() as db:
            current = db.execute(JOB + " WHERE r.id=?", (job["id"],)).fetchone()
            if not current or current["generation"] != job["generation"]:
                return
            if current["state"] == "stopping":
                self.finish(db, current, "已停止接力。", "stopped")
            elif current["state"] in ("running", "waiting_lock"):
                if current["wrote"]:
                    self._review_write(db, current)
                else:
                    self.finish(db, current, "存储故障，执行中断。请检查存储后重新发起任务重试。", "failed")
        self.continuations.cancel(job["id"])

    def worker(self, name, signal):
        # Only this slot clears its signal, always before the queue check.
        pending = None
        delay = .25
        while not self.stopping.is_set():
            signal.clear()
            if self.stopping.is_set():
                return
            try:
                if pending is not None:
                    self._settle_storage_failure(pending)
                    pending = None
                    self.notify_all()
                pending = self.claim(name)
                if pending:
                    self.execute(pending)
                    pending = None
                else:
                    signal.wait(self._retry_timeout(name))
                delay = .25
            except StorageError:
                # Preserve the pending identity while storage is unavailable.
                # Restart also reconciles its durable running state.
                self.stopping.wait(delay)
                delay = min(5, delay * 2)

    def stream(self, key):
        """Read a consistent task snapshot, releasing SQLite before every yield."""
        cursor, status = 0, None
        while True:
            with open_existing(self.store.path) as db, db:
                db.execute("BEGIN")
                scope = "(task_id=? OR task_id IN (SELECT task_id FROM plan_jobs WHERE plan_id=?))"
                current = db.execute(f"""SELECT state,agent,id FROM runs WHERE {scope}
                                        ORDER BY state IN {ACTIVE} DESC,trigger_seq DESC LIMIT 1""",
                                     (key, key)).fetchone()
                events = db.execute(f"""SELECT seq,payload FROM events WHERE {scope} AND seq>?
                                        ORDER BY seq""", (key, key, cursor)).fetchall()
            for cursor, payload in events:
                yield json.loads(payload)
            if not current or current[0] not in ACTIVE:
                yield dict(type="done")
                return
            if status != current:
                yield dict(type="busy", agent=current[1], state=current[0])
                status = current
            if self.stopping.wait(.15):
                return
