"""Host-only plan and tool decisions. No worker waits for human input."""
import json
from uuid import uuid4

import demo
from . import dag, queue_policy, routing, tasks
from .agent import ModelError
from .planning.decompose import REQUIRED_TOOLS, Step
from .planning.select import eligible
from .planning.targets import target_for
from .project import _target


def prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS human_requests(
        id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, node_id TEXT NOT NULL,
        revision INTEGER NOT NULL, agent TEXT NOT NULL, detail TEXT NOT NULL, state TEXT NOT NULL)""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS pending_decision
                  ON human_requests(plan_id,node_id) WHERE state='pending'""")
    db.execute("""CREATE TABLE IF NOT EXISTS human_grants(
        task_id TEXT PRIMARY KEY, request_id TEXT NOT NULL)""")
    # Keep unexecuted arguments and prior observations out of events and public tickets.
    db.execute("""CREATE TABLE IF NOT EXISTS human_turns(
        run_id TEXT PRIMARY KEY, request_id TEXT UNIQUE NOT NULL, snapshot TEXT NOT NULL)""")
    # A rejected decision is not a resumable turn until the host requests a new ticket.
    db.execute("""CREATE TABLE IF NOT EXISTS human_rejected(
        task_id TEXT PRIMARY KEY, request_id TEXT UNIQUE NOT NULL, snapshot TEXT NOT NULL)""")


def _record(db, plan, key, node, agent, state):
    run = plan.get("run_id") if isinstance(plan, dict) else None
    source = dict(task_id=plan["id"]) if run else dict(plan_id=plan["id"], node_id=node)
    tasks.append(db, plan["thread"], plan["id"], run,
                 dict(type="human_review", request_id=key, agent=agent, state=state, **source))


def _open(db, plan, node, revision, agent, detail):
    key = uuid4().hex
    db.execute("INSERT INTO human_requests VALUES(?,?,?,?,?,?,'pending')",
               (key, plan["id"], node, revision, agent, json.dumps(detail, ensure_ascii=False)))
    _record(db, plan, key, node, agent, "pending")
    return key


def _latest(db, plan_id, node):
    return db.execute("""SELECT * FROM human_requests WHERE plan_id=? AND node_id=?
                         ORDER BY rowid DESC LIMIT 1""", (plan_id, node)).fetchone()


def _scope(rules, node, member):
    key = node["node_id"]
    kind = "edit" if key.startswith("repair-") else rules["kinds"][key]
    tools = REQUIRED_TOOLS[kind]
    ask = [tool for tool in tools if member.permissions.decision(tool) == "ask"]
    if not ask or not eligible(Step(key, kind, ""), member, can_ask=True):
        return None
    scope = dict(operation=kind, path=target_for(rules, key), tools=ask)
    if "run_tests" in ask:
        scope["suite"] = str(member.suite or "pet_suite.py")
    return scope


def granted_tools(db, job, member):
    row = db.execute("""SELECT r.agent,r.detail FROM human_grants g
                        JOIN human_requests r ON r.id=g.request_id
                        WHERE g.task_id=? AND r.state IN ('approve','task')""",
                     (job["task_id"],)).fetchone()
    if row:
        scope = json.loads(row["detail"])
        if (row["agent"] == job["agent"] and scope["path"] == (job["filename"] or demo.FILE)
                and ("suite" not in scope or scope["suite"] == str(member.suite or "pet_suite.py"))):
            return tuple(scope["tools"])
    return ()


def _chat_scope(job, member, action):
    tool = action["name"]
    scope = dict(operation=tool, tools=[tool], root=job["root"])
    if tool in ("measure", "append_timer"):
        scope.update(slept=action["slept"], elapsed=action["elapsed"])
    else:
        name = action.get("path") if tool == "write_file" else job["filename"] or demo.FILE
        _target(job["root"], name, tool == "write_file")
        scope["path"] = name
        if tool == "run_tests":
            scope["suite"] = str(member.suite or "pet_suite.py")
    return scope


class ChatTurn:
    """One charged decision can resume exactly once with its original observations."""
    def __init__(self, db, job, member):
        self.job = job
        self.grants = [json.loads(row[0]) for row in db.execute(
            """SELECT h.detail FROM human_requests h JOIN runs r ON r.id=h.node_id
               WHERE h.plan_id=? AND h.agent=? AND h.state='task' AND r.task_id=h.plan_id""",
            (job["task_id"], job["agent"]))]
        row = db.execute("""SELECT t.snapshot,h.detail,h.agent FROM human_turns t
                            JOIN human_requests h ON h.id=t.request_id
                            WHERE t.run_id=? AND h.state IN ('approve','task')""", (job["id"],)).fetchone()
        self.saved = json.loads(row["snapshot"]) if row else None
        if row and (row["agent"] != job["agent"] or
                    json.loads(row["detail"]) != _chat_scope(job, member, self.saved["action"])):
            raise ModelError("已批准的工具或目标已变化。")

    def allows(self, member, action, observations, seen, corrected_edit):
        self.scope = _chat_scope(self.job, member, action)
        if (self.saved and action is self.saved["action"]) or self.scope in self.grants:
            return True
        self.snapshot = dict(action=action, observations=observations, seen=seen, corrected_edit=corrected_edit)
        return False

    def pause(self, db, job):
        _ask_turn(db, job, self.scope, json.dumps(self.snapshot, ensure_ascii=False))


def _ask_turn(db, job, scope, snapshot):
    source = dict(id=job["task_id"], thread=job["thread"], run_id=job["id"])
    key = _open(db, source, job["id"], job["generation"], job["agent"], scope)
    db.execute("INSERT INTO human_turns VALUES(?,?,?)", (job["id"], key, snapshot))
    db.execute("UPDATE runs SET state='waiting_approval' WHERE id=?", (job["id"],))


def cancel_rejected(db, task_id):
    """Forget the private checkpoint in the caller's stop transaction, retaining the rejection."""
    return db.execute("DELETE FROM human_rejected WHERE task_id=?", (task_id,)).rowcount > 0


def discard_turn(db, run_id):
    db.execute("""UPDATE human_requests SET state='cancelled' WHERE state='pending'
                  AND id=(SELECT request_id FROM human_turns WHERE run_id=?)""", (run_id,))
    db.execute("DELETE FROM human_turns WHERE run_id=?", (run_id,))


class HumanReview:
    def __init__(self, scheduler):
        self.q = scheduler

    def plan_gate(self, db, plan, request, admission):
        """Return approved requirements, or None to keep the whole plan on hold."""
        if admission and any(self.q.members[n["agent_id"]].permissions.mode == "Plan"
                             for n in request["nodes"]):
            _open(db, plan, "", 1, request["planner"]["leader"], dict(notes=[]))
            return None
        ticket = _latest(db, plan["id"], "")
        if ticket and ticket["state"] == "pending":
            return None
        return json.loads(ticket["detail"])["notes"] if ticket else []

    def tool_gate(self, db, plan, rules, node):
        """Return (ready, grant). A grant is scoped to the actual queued task."""
        key, agent = node["node_id"], node["agent_id"]
        previous = _latest(db, plan["id"], key)
        if previous and previous["state"] in ("pending", "reject"):
            return False, None
        scope = _scope(rules, node, self.q.members[agent])
        if not scope:
            return True, None
        grant = db.execute("""SELECT id FROM human_requests r WHERE plan_id=? AND agent=? AND detail=?
            AND (state='task' OR (state='approve' AND node_id=? AND revision=?
                 AND NOT EXISTS (SELECT 1 FROM human_grants WHERE request_id=r.id))) LIMIT 1""",
            (plan["id"], agent, json.dumps(scope, ensure_ascii=False), key, node["revision"])).fetchone()
        if grant:
            return True, grant[0]
        _open(db, plan, key, node["revision"], agent, scope)
        return False, None

    def pending(self, thread):
        with self.q.tx() as db:
            items = []
            for row in db.execute("""SELECT r.*,p.request,p.root FROM human_requests r
                    JOIN plans p ON p.id=r.plan_id WHERE p.thread=? AND r.state='pending'
                    ORDER BY r.rowid""", (thread,)):
                req = json.loads(row["request"])
                item = dict(row)
                item.pop("request")
                item.update(json.loads(item.pop("detail")), goal=req["text"],
                            kind="tool" if row["node_id"] else "plan")
                if not row["node_id"]:
                    item.update(nodes=req["nodes"], files=req["planner"].get("targets", {}),
                                filename=req["planner"].get("filename"))
                items.append(item)
            for row in db.execute("""SELECT h.id,h.agent,h.revision,h.detail,h.state,r.task_id,r.id AS run_id,
                    j.plan_id,j.node_id,
                    json_extract(e.payload,'$.text') AS goal FROM human_turns c
                    JOIN human_requests h ON h.id=c.request_id JOIN runs r ON r.id=c.run_id
                    JOIN tasks t ON t.id=r.task_id JOIN events e ON e.seq=t.first_seq
                    LEFT JOIN plan_jobs j ON j.task_id=r.task_id
                    WHERE t.thread=? AND h.state='pending' AND r.state='waiting_approval'
                    ORDER BY h.rowid""", (thread,)):
                item = dict(row)
                item.update(json.loads(item.pop("detail")), kind="tool")
                items.append(item)
            return items

    @staticmethod
    def reconcile(db, plan_id, graph):
        """A withdrawn or superseded step must never inherit its old approval."""
        nodes = {n["node_id"]: n for n in graph["nodes"]}
        # Skip chat history when a later dispatch reuses the task ID as its graph ID.
        for ticket in db.execute("""SELECT h.* FROM human_requests h WHERE h.plan_id=?
                AND h.state IN ('pending','reject')
                AND NOT EXISTS (SELECT 1 FROM runs r WHERE r.id=h.node_id AND r.task_id=h.plan_id)""",
                (plan_id,)):
            key = ticket["node_id"]
            if not key and graph["state"] != "cancelled":
                if ticket["state"] == "pending":
                    raise tasks.Conflict("待批计划请通过 human.revise 补充要求。")
                continue
            if key and nodes[key]["state"] == "ready" and nodes[key]["revision"] == ticket["revision"]:
                continue
            db.execute("UPDATE human_requests SET state='cancelled' WHERE id=?", (ticket["id"],))

    @staticmethod
    def _current(db, thread, key, state="pending"):
        ticket = db.execute("SELECT * FROM human_requests WHERE id=? AND state=?", (key, state)).fetchone()
        if ticket:
            plan = db.execute("SELECT * FROM plans WHERE id=? AND thread=?",
                              (ticket["plan_id"], thread)).fetchone()
            if plan and plan["state"] in ("waiting", "blocked"):
                return plan, ticket
        raise tasks.Conflict("申请已处理、已失效或不属于当前群。")

    def revise(self, thread, key, note):
        if not isinstance(note, str) or not 1 <= len(note.strip()) <= 600:
            raise ValueError("补充要求须为 1 到 600 个字符。")
        with self.q.tx() as db:
            plan, ticket = self._current(db, thread, key)
            if ticket["node_id"]:
                raise ValueError("只能补充待批准的计划。")
            detail = json.loads(ticket["detail"])
            detail["notes"].append(note.strip())
            db.execute("UPDATE human_requests SET state='updated' WHERE id=?", (key,))
            return _open(db, plan, "", ticket["revision"] + 1, ticket["agent"], detail)

    def _check(self, db, plan, ticket):
        rules = json.loads(plan["request"])["planner"]
        group = routing.group(db, plan["thread"])
        leader = self.q.members.get(rules["leader"])
        if (not group or group["root"] != plan["root"] or rules["leader"] not in group["members"]
                or not leader or not leader.dispatch_enabled):
            raise ValueError("工程、统筹人或委派权限已改变。")
        nodes = dag.describe(db, plan["id"])["nodes"]
        if ticket["node_id"]:
            nodes = [n for n in nodes if n["node_id"] == ticket["node_id"] and n["state"] == "ready"
                     and n["revision"] == ticket["revision"] and n["agent_id"] == ticket["agent"]]
            if not nodes:
                raise tasks.Conflict("原步骤已失效。")
        for node in nodes:
            key, agent = node["node_id"], node["agent_id"]
            if key == "summary":
                continue
            kind = "edit" if key.startswith("repair-") else rules["kinds"][key]
            member = self.q.members.get(agent)
            if (agent not in group["members"] or agent not in leader.dispatch_members or not member
                    or not eligible(Step(key, kind, ""), member, can_ask=True)):
                raise ValueError(f"成员 {agent} 或执行权限已改变。")
            if REQUIRED_TOOLS[kind]:
                _target(plan["root"], target_for(rules, key), False)
            if ticket["node_id"] and _scope(rules, node, member) != json.loads(ticket["detail"]):
                raise tasks.Conflict("操作范围已改变，请重新申请。")

    def _turn_job(self, db, thread, ticket, state, *, check_scope=True):
        from . import collaboration
        from .scheduler import JOB
        job = db.execute(JOB + """ WHERE r.id=? AND t.thread=? AND r.state=?
                         AND p.generation=? AND r.agent=? AND r.task_id=?""",
                         (ticket["run_id"], thread, state, ticket["revision"], ticket["agent"],
                          ticket["plan_id"])).fetchone()
        if not job:
            raise tasks.Conflict("当前会话与工具申请不匹配。")
        if check_scope:
            member = self.q.members.get(job["agent"])
            saved = json.loads(ticket["snapshot"])
            action = saved["action"]
            if (not member or collaboration.check(db, job)
                    or not member.can_request(action["name"], saved["observations"])
                    or _chat_scope(job, member, action) != json.loads(ticket["detail"])):
                raise tasks.Conflict("工具、成员或权限已变化，不能继续原操作。")
        return job

    def _decide_turn(self, db, thread, key, decision, ticket):
        job = self._turn_job(db, thread, ticket, "waiting_approval", check_scope=decision != "reject")
        db.execute("UPDATE human_requests SET state=? WHERE id=?", (decision, key))
        _record(db, dict(id=job["task_id"], thread=thread, run_id=job["id"]),
                key, job["id"], job["agent"], decision)
        if decision == "reject":
            self.q.finish(db, job, "用户拒绝了本次工具操作。", "stopped")
            # Branches and delegations have already settled their graph or parent.
            db.execute("""INSERT INTO human_rejected
                SELECT :task,:key,:snapshot
                WHERE NOT EXISTS (SELECT 1 FROM plan_jobs WHERE task_id=:task)
                  AND NOT EXISTS (SELECT 1 FROM delegated WHERE child=:task
                                  OR parent_run IN (SELECT id FROM runs WHERE task_id=:task))""",
                dict(task=job["task_id"], key=key, snapshot=ticket["snapshot"]))
        else:
            queue_policy.resume(db, job["id"], "waiting_approval")

    def decide(self, thread, key, decision):
        """Only a trusted host call can approve. Text sent by a participant has no effect."""
        if decision not in ("approve", "reject", "task"):
            raise ValueError("无效的审批决定。")
        with self.q.tx() as db:
            turn = db.execute("""SELECT h.*,c.run_id,c.snapshot FROM human_requests h
                                  JOIN human_turns c ON c.request_id=h.id
                                  WHERE h.id=? AND h.state='pending'""", (key,)).fetchone()
            if turn:
                self._decide_turn(db, thread, key, decision, turn)
            else:
                plan, ticket = self._current(db, thread, key)
                node = ticket["node_id"]
                if decision == "task" and not node:
                    raise ValueError("计划批准不能授予工具权限。")
                if decision != "reject":
                    self._check(db, plan, ticket)
                elif not node:
                    dag.cancel(db, plan["id"], reason="用户拒绝了计划。")
                db.execute("UPDATE human_requests SET state=? WHERE id=?", (decision, key))
                _record(db, plan, key, node, ticket["agent"], decision)
                self.q.collaboration.schedule(db, plan["id"])
        self.q.notify_all()

    def retry(self, thread, key):
        with self.q.tx() as db:
            turn = db.execute("""SELECT h.*,r.id AS run_id,c.snapshot FROM human_requests h
                JOIN runs r ON r.id=h.node_id AND r.task_id=h.plan_id
                LEFT JOIN human_rejected c ON c.request_id=h.id AND c.task_id=r.task_id
                WHERE h.id=? AND h.state='reject'""", (key,)).fetchone()
            if turn:
                if turn["snapshot"] is None:
                    raise tasks.Conflict("该工具申请已失效，不能重新申请。")
                job = self._turn_job(db, thread, turn, "stopped")
                _ask_turn(db, job, json.loads(turn["detail"]), turn["snapshot"])
                cancel_rejected(db, job["task_id"])
            else:
                plan, ticket = self._current(db, thread, key, "reject")
                if not ticket["node_id"]:
                    raise ValueError("已拒绝的计划不能重启。")
                db.execute("UPDATE human_requests SET state='retried' WHERE id=?", (key,))
                self.q.collaboration.schedule(db, plan["id"])
        self.q.notify_all()
