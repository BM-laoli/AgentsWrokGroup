"""Project trusted group messages and ready DAG attempts into the live scheduler.

The caller's SQLite transaction covers the graph, delivery, task and run. No
worker, model or network operation is started before that commit.
"""
from contextlib import contextmanager
from dataclasses import replace
import json
from os.path import abspath, normcase, realpath
from pathlib import Path
from uuid import uuid4

import demo
from . import dag, human, project_memory, queue_policy, routing, run_limits, tasks
from .acceptance import verified_receipt
from .planning import execution, reassign, report
from .planning.targets import target_for


def prepare(db):
    routing.prepare(db)
    dag.prepare(db)
    db.execute("""CREATE TABLE IF NOT EXISTS plans(
        id TEXT PRIMARY KEY, thread TEXT NOT NULL, root TEXT NOT NULL,
        request TEXT NOT NULL, message_id INTEGER, state TEXT, receipt TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS plan_jobs(
        task_id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, node_id TEXT NOT NULL,
        attempt_id TEXT UNIQUE NOT NULL, agent_id TEXT NOT NULL, message_id INTEGER)""")
    db.execute("CREATE INDEX IF NOT EXISTS plan_attempts ON plan_jobs(plan_id,node_id)")


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def check_root(group, root):
    if normcase(group["root"]) != normcase(realpath(root)):
        raise ValueError("派单工程与群绑定的工程不一致。")


def scoped_member(db, job, registry):
    """Bind addresses and dispatch permission for this run, preserving its grants."""
    member = registry[job["agent"]]
    # A restarted worker can narrow access, never import newer notes into an old run.
    snapshot = project_memory.load(db, job["id"])
    visible = {scope: snapshot[scope] for scope, allowed in (
        ("group", member.read_group_memory), ("project", member.read_project_memory))
        if allowed and snapshot[scope]}
    member = replace(member, memory_snapshot=visible or None)
    group = routing.group(db, job["thread"])
    # A delegated reply has exactly one destination, even after a lock wait
    # or a restart. Resolve it from the persisted relationship, not the role.
    parent = db.execute("""SELECT p.agent FROM delegated d JOIN runs p ON p.id=d.parent_run
                           WHERE d.child=?""", (job["task_id"],)).fetchone()
    if parent:
        member = replace(member, delegated_by=parent[0], can_dispatch=False)
    elif (member.permissions.mode == "Edit" and member.dispatch_enabled and job["first_seq"] == job["trigger_seq"]
            and len(set(member.dispatch_members)) == len(member.dispatch_members) >= 2
            and job["agent"] not in member.dispatch_members
            and job["remaining"] >= len(member.dispatch_members)+2 and not job["reply_from"]
            and not db.execute("SELECT 1 FROM plan_jobs WHERE task_id=?", (job["task_id"],)).fetchone()
            and set(member.dispatch_members) <= set(group["members"] if group else registry)):
        member = replace(member, can_dispatch=True)
    if not group:
        if (member.tool_grants is not None or job["agent"] != member.name
                or (parent and parent[0] not in demo.AGENTS)
                or (member.can_dispatch and set(member.dispatch_members) - demo.AGENTS.keys())):
            return replace(member, identity=job["agent"], peers=tuple(registry))
        return member
    peers = tuple(group["members"])
    member = replace(member, identity=job["agent"], peers=peers,
                     skill_paths=tuple(group["project_skills"] + group["global_skills"]))
    return execution.bind(db, job, member, registry)


def check(db, job, *, claim=False):
    """An ID already bound at send time must never resolve to a replacement."""
    group = routing.group(db, job["thread"])
    if not group:
        return
    try:
        check_root(group, job["root"])
    except ValueError as exc:
        return str(exc)
    link = db.execute("SELECT * FROM plan_jobs WHERE task_id=?", (job["task_id"],)).fetchone()
    if link and not dag.valid(db, link["attempt_id"]):
        return "任务已取消或上游版本已失效。"
    mid = link["message_id"] if link and link["agent_id"] == job["agent"] else None
    reason = routing.check(db, job["thread"], job["agent"], mid)
    if claim and mid and not reason:
        routing.claim(db, job["thread"], job["agent"], mid)
    return reason


def collects(db, task_id, recipient):
    """A reply to the dispatch's resolved join ID is a branch result.

    Use the persisted edge, not the original display name or who dispatched.
    Ordinary handoffs, including ones in a host-defined plan, stay independent.
    """
    return db.execute("""SELECT 1 FROM plan_jobs j JOIN plans p ON p.id=j.plan_id
        WHERE j.task_id=? AND json_extract(p.request,'$.planner.leader')=?
        UNION ALL
        SELECT 1 FROM plan_jobs j JOIN plans p ON p.id=j.plan_id
        JOIN dag_nodes n ON n.graph_id=p.id AND n.node_id=?
        WHERE j.task_id=? AND p.message_id IS NOT NULL
          AND json_extract(p.request,'$.join') IS NOT NULL
          AND json_extract(n.spec,'$.agent_id')=n.node_id
          AND EXISTS (SELECT 1 FROM json_each(n.spec,'$.depends_on') WHERE value=j.node_id)""",
        (task_id, recipient, recipient, task_id)).fetchone() is not None


class Collaboration:
    def __init__(self, scheduler):
        self.scheduler = scheduler

    def configure(self, thread, root, members, **skills):
        """Bind a group to a project and replace its roster of stable IDs."""
        for agent in members:
            self.scheduler._check_member(agent)
        q = self.scheduler
        with q.tx() as db:
            previous = routing.group(db, thread)
            routing.configure(db, thread, abspath(root), members, **skills)
            removed = previous["members"].keys() - members.keys() if previous else set()
            if removed:
                cancelled = q.revoke_members(db, thread, removed)
        if removed:
            # Lock callbacks can re-enter the scheduler. Release only after commit.
            for run_id in cancelled:
                q.continuations.cancel(run_id)
            q.notify_all()

    def dispatch(self, key, thread, text, targets, *, join=None, root=demo.ROOT, shared_budget=None):
        """Send one message with a list of IDs or a mapping of ID to work."""
        request = dict(text=text, targets=targets, join=join)
        if shared_budget is not None:
            request["shared_budget"] = shared_budget
        return self._submit(key, thread, request, root)

    def plan(self, key, thread, text, nodes, *, root=demo.ROOT, auto_seal=True, shared_budget=None):
        """Schedule a host-defined graph. Node agent_id values must be stable IDs."""
        request = dict(text=text, nodes=nodes, auto_seal=auto_seal)
        if shared_budget is not None:
            request["shared_budget"] = shared_budget
        return self._submit(key, thread, request, root)

    def _submit(self, key, thread, request, root):
        q = self.scheduler
        with q.tx() as db:
            receipt = self._create(db, key, thread, request, root)
        q.notify_all()
        return receipt

    def from_member(self, db, job, targets):
        """Divide the remaining root budget among the branches and the join."""
        available = job["remaining"]
        owner = job["agent"]
        member = self.scheduler.members[owner]
        if (available < len(targets)+1 or member.permissions.mode != "Edit"
                or not member.dispatch_enabled or job["first_seq"] != job["trigger_seq"]
                or owner in targets or len(targets) < 2 or set(targets) != set(member.dispatch_members)):
            raise ValueError("当前任务不能拆分。")
        names = (owner, *member.dispatch_members)
        if routing.group(db, job["thread"]):
            for name in targets:
                routing.resolve(db, job["thread"], {"id": name}, sender=job["agent"])
        part, extra = divmod(available,len(names))
        budgets = {name:part + (i >= len(names)-extra) for i,name in enumerate(names)}
        key = job["task_id"]
        original = db.execute("SELECT payload FROM events WHERE seq=?", (job["first_seq"],)).fetchone()
        request = dict(text="\n".join(f"{k}  {v}" for k,v in targets.items()), targets=targets,
                       join=owner, goal=json.loads(original[0])["text"], budgets=budgets)
        if job["filename"]:
            request["filename"] = job["filename"]
        db.execute("SAVEPOINT member_dispatch")
        try:
            tasks.append(db, job["thread"], key, job["id"],
                         dict(type="decision", agent=owner, action="dispatch", to=list(targets)))
            self._create(db, key, job["thread"], request, job["root"], parent=job)
            db.execute("UPDATE tasks SET remaining=0 WHERE id=?", (key,))
            db.execute("UPDATE runs SET state='handed_off' WHERE id=?", (job["id"],))
        except Exception:
            db.execute("ROLLBACK TO member_dispatch")
            raise
        finally:
            db.execute("RELEASE member_dispatch")

    def _create(self, db, key, thread, request, root, *, parent=None):
        q = self.scheduler
        root = realpath(root)
        actor = parent["agent"] if parent else demo.USER
        old = db.execute("SELECT * FROM plans WHERE id=?", (key,)).fetchone()
        if old:
            if ((thread and thread != old["thread"]) or root != old["root"]
                    or _json(request) != old["request"]):
                raise tasks.Conflict("请求编号已被其他分工使用。")
            return json.loads(old["receipt"])
        if not parent and db.execute("SELECT 1 FROM tasks WHERE id=?", (key,)).fetchone():
            raise tasks.Conflict("请求编号已被其他任务使用。")
        thread = thread or uuid4().hex
        group = routing.group(db, thread)
        if group:
            check_root(group, root)
        else:
            builtins = Path(__file__).resolve().parents[1] / "skills"
            routing.configure(db, thread, root, {k: v.name for k, v in q.members.items()},
                              global_skills=[builtins / v.skill for v in q.members.values() if v.skill])
        text = request["text"]
        mid = None
        if "targets" in request:
            message = routing.send(db, thread, key, text, request["targets"], actor=actor)
            mid = message["message_id"]
            nodes = [dict(node_id=d["agent_id"], agent_id=d["agent_id"], prompt=d["work"])
                     for d in message["deliveries"]]
            names = [n["agent_id"] for n in nodes]
            join = request["join"]
            if join:
                owner = routing.resolve(db, thread, join)
                if owner in names:
                    raise ValueError("汇总成员不能同时作为分支收件人。")
                nodes.append(dict(node_id=owner, agent_id=owner, depends_on=names,
                                  prompt="汇总各分支的实际结果和未解决的问题，直接答复林一。原需求为 " + request.get("goal", text)))
        else:
            nodes = request["nodes"]
            names = list(dict.fromkeys(n["agent_id"] for n in nodes if not n.get("depends_on")))
        if not names:
            raise ValueError("请至少指定一位可执行的成员。")
        for node in nodes:
            agent = node["agent_id"]
            q._check_member(agent)
            routing.resolve(db, thread, {"id": agent})
        leader = request.get("planner", {}).get("leader")
        dag.create(db, key, nodes, owner=leader or actor, auto_seal=request.get("auto_seal", True))
        if "shared_budget" in request:
            run_limits.share(db, key, request["shared_budget"])
        db.execute("INSERT INTO plans(id,thread,root,request,message_id) VALUES (?,?,?,?,?)",
                   (key, thread, root, _json(request), mid))
        if leader:
            names = [leader]
        tasks.append(db, thread, key, parent["id"] if parent else None, dict(type="message", agent=actor, message_id=mid,
                     text=" ".join("@" + name for name in names) + " " + text, plan_id=key))
        self.schedule(db, key, admission=True)
        receipt = self._receipt(db, key)
        db.execute("UPDATE plans SET receipt=? WHERE id=?", (_json(receipt), key))
        return receipt

    @staticmethod
    def _receipt(db, key):
        plan = db.execute("SELECT * FROM plans WHERE id=?", (key,)).fetchone()
        if not plan:
            raise ValueError("未找到分工。")
        jobs = [dict(r) for r in db.execute("""SELECT task_id,node_id,agent_id,attempt_id
                    FROM plan_jobs WHERE plan_id=? ORDER BY rowid""", (key,))]
        return dict(thread=plan["thread"], plan_id=key, message_id=plan["message_id"], jobs=jobs)

    def describe(self, key):
        with self.scheduler.tx() as db:
            return dict(self._receipt(db, key), graph=dag.describe(db, key))

    def schedule(self, db, key, *, admission=False):
        plan = db.execute("SELECT * FROM plans WHERE id=?", (key,)).fetchone()
        thread = plan["thread"]
        mid = plan["message_id"]
        request = json.loads(plan["request"])
        budgets = request.get("budgets", {})
        rules = request.get("planner", {})
        notes = self.scheduler.human.plan_gate(db, plan, request, admission) if rules else []
        targets = {d["agent_id"] for d in routing.message(db, mid)["deliveries"]
                   if d["state"] in ("ready", "running")} if mid else set()
        for item in dag.ready(db, key) if notes is not None else ():
            if rules and item["agent_id"] in self.scheduler.offline:
                item = reassign.available(db, self.scheduler, plan, rules, item)
            name = item["agent_id"]
            # A persisted downstream node can become ready after restart with
            # a smaller registry. Settle it without rolling back its predecessor.
            if name not in self.scheduler.members:
                reason = f"成员 {name} 未注册，无法执行分工。"
                node = dag.claim(db, key, item["node_id"])
                if node:
                    dag.fail(db, node["attempt_id"], reason, retryable=False)
                    if name in targets and name == node["node_id"]:
                        routing.withdraw(db, mid, name, reason)
                    tasks.append(db, thread, key, None, dict(type="error", message=reason,
                                                            plan_id=key, node_id=node["node_id"]))
                continue
            grant = None
            if rules:
                ready, grant = self.scheduler.human.tool_gate(db, plan, rules, item)
                if not ready:
                    continue
            if admission and queue_policy.full(db, name, self.scheduler.queue_limit):
                raise tasks.QueueFull("等待队列已满，本次分工未派出。")
            node = dag.claim(db, key, item["node_id"])
            if node is None:
                continue
            task_id, run_id = uuid4().hex, uuid4().hex
            prompt = node["prompt"]
            if notes:
                prompt += "\n用户批准的补充要求\n" + "\n".join(notes)
            if node.get("issue"):
                prompt += "\n本次修订原因 " + node["issue"]
            contract = {k: node[k] for k in ("requires", "maximum") if node.get(k)}
            if contract:
                prompt += "\n请将回复正文写成满足以下条件的 JSON 对象 " + _json(contract)
            if node["inputs"]:
                prompt += "\n已确认的前置结果（按步骤编号）\n" + _json(node["inputs"])
            sender = demo.USER
            if "planner" in request and node["node_id"] != "summary":
                sender = request["planner"]["leader"]
                if node["node_id"].startswith("repair-"):
                    prompt += "\n本轮仍遵循原验收要求 " + request["text"]
            elif budgets and name != request["join"]:
                sender = request["join"]
                prompt += f"\n完成后请直接向 {sender} 发送你自己的结果，宿主负责汇总。"
            event = dict(type="assignment", agent=sender, text=f"@{name} {prompt}",
                         sources=list(node["inputs"]),
                         plan_id=key, node_id=node["node_id"], attempt_id=node["attempt_id"])
            if rules and node["node_id"] == "summary":
                facts = report.repair_facts(db, key, rules)
                if facts:
                    event["repair_facts"] = facts
                    event["text"] += ("\n根据宿主核实的实际执行记录汇总，包括首轮、返工和复测。"
                                      "请按交付重点排列事实行，正文只用原句，每行一次，不要增删或改写。\n"
                                      + "\n".join(facts))
            seq = tasks.append(db, thread, task_id, run_id, event)
            db.execute("INSERT INTO tasks(id,thread,first_seq,remaining,root) VALUES(?,?,?,?,?)",
                       (task_id, thread, seq, budgets.get(name, demo.MAX_CALLS), plan["root"]))
            filename = target_for(rules, node["node_id"]) if rules else request.get("filename", demo.FILE)
            if filename != demo.FILE:
                db.execute("INSERT INTO task_targets VALUES(?,?)", (task_id, filename))
            if grant:
                db.execute("INSERT INTO human_grants VALUES(?,?)", (task_id, grant))
            db.execute("""INSERT INTO plan_jobs(task_id,plan_id,node_id,attempt_id,agent_id,message_id)
                          VALUES(?,?,?,?,?,?)""",
                       (task_id, key, node["node_id"], node["attempt_id"], name,
                        mid if name in targets and name == node["node_id"] else None))
            self.scheduler._enqueue(db, run_id, task_id, name, seq)
        graph = dag.describe(db, key)
        state = graph["state"]
        if state != plan["state"]:
            db.execute("UPDATE plans SET state=? WHERE id=?", (state, key))
            detail = ""
            if state == "waiting":
                detail = "、".join(n["agent_id"] + " 等待 " + "、".join(n["depends_on"] + n["extra"])
                                  for n in graph["nodes"] if n["state"] == "waiting")
            if state == "blocked":
                detail = "、".join(graph["blockers"]) + " 未完成"
            tasks.append(db, thread, key, None, dict(type="plan", plan_id=key, state=state, detail=detail))

    def finish(self, db, job, state, result):
        link = db.execute("""SELECT j.*, json_extract(p.request,'$.planner') AS planner
                             FROM plan_jobs j JOIN plans p ON p.id=j.plan_id
                             WHERE j.task_id=?""", (job["task_id"],)).fetchone()
        if not link:
            return False
        attempt = link["attempt_id"]
        if state == "done" and link["planner"]:
            try:
                execution.complete(db, job, link, result)
            except ValueError as exc:
                dag.fail(db, attempt, str(exc), retryable=False)
                tasks.append(db, job["thread"], job["task_id"], job["id"],
                             dict(type="error", plan_id=link["plan_id"], node_id=link["node_id"],
                                  message=str(exc)))
            self.schedule(db, link["plan_id"])
            return True
        # Reissuing a node starts its entire task again, including earlier
        # turns. Consult durable intents, not the pre-execution job snapshot.
        retryable = state != "review" and not db.execute(
            "SELECT 1 FROM runs WHERE task_id=? AND wrote=1 LIMIT 1", (job["task_id"],)
        ).fetchone()
        if state == "done":
            required = db.execute("""SELECT json_extract(spec,'$.test_revision') FROM dag_nodes
                                     WHERE attempt_id=?""", (attempt,)).fetchone()
            if required and required[0]:
                if verified_receipt(db, job["task_id"], job["filename"] or demo.FILE, required[0]) is None:
                    state, result = "failed", "缺少指定版本的成功测试回执。"
        if state == "done":
            artifact = result
            if result.startswith("{"):
                try:
                    data = json.loads(result)
                    _json(data).encode("utf8")  # reject non-finite numbers and unpaired surrogates
                    artifact = data
                except (ValueError, RecursionError):
                    pass
            accepted = dag.complete(db, attempt, artifact, retryable=retryable)
            if accepted and link["message_id"]:
                routing.ack(db, link["message_id"], link["agent_id"], result)
            elif not accepted and not retryable and link["message_id"]:
                routing.withdraw(db, link["message_id"], link["agent_id"], "已进入写入阶段，请先核对结果。")
        elif state == "stopped":
            dag.cancel_attempt(db, attempt, result)
            if link["message_id"] and self._cancelled(db, link):
                routing.withdraw(db, link["message_id"], link["agent_id"], result)
        else:
            dag.fail(db, attempt, result, retryable=retryable)
            if link["message_id"]:
                settle = routing.fail if retryable else routing.withdraw
                settle(db, link["message_id"], link["agent_id"], result)
        self.schedule(db, link["plan_id"])
        return True

    @staticmethod
    def _cancelled(db, link):
        graph = dag.describe(db, link["plan_id"])
        return any(node["node_id"] == link["node_id"] and node["state"] == "cancelled"
                   for node in graph["nodes"])

    @contextmanager
    def change(self, key):
        """Apply trusted DAG mutations and reconcile invalidated and new attempts."""
        q = self.scheduler
        cancelled = []
        with q.tx() as db:
            thread = self._receipt(db, key)["thread"]
            revisions = dict(db.execute("SELECT node_id,revision FROM dag_nodes WHERE graph_id=?", (key,)))
            yield db
            graph = dag.describe(db, key)
            q.human.reconcile(db, key, graph)
            for node in graph["nodes"]:
                # Validate additions and rework before any queue changes. A
                # departed member must not prevent cancellation of old work.
                if revisions.get(node["node_id"]) != node["revision"]:
                    self.scheduler._check_member(node["agent_id"])
                    routing.resolve(db, thread, {"id": node["agent_id"]})
            removed = {node["node_id"] for node in graph["nodes"] if node["state"] == "cancelled"}
            for job in db.execute("SELECT * FROM plan_jobs WHERE plan_id=? AND message_id IS NOT NULL", (key,)):
                if graph["state"] == "cancelled" or job["node_id"] in removed:
                    routing.withdraw(db, job["message_id"], job["agent_id"], "分工取消")
            rows = db.execute(f"""SELECT j.attempt_id,r.id,r.state,r.task_id,t.thread
                FROM plan_jobs j JOIN runs r ON r.task_id=j.task_id JOIN tasks t ON t.id=r.task_id
                WHERE j.plan_id=? AND r.state IN {tasks.ACTIVE}""", (key,)).fetchall()
            for row in rows:
                if dag.valid(db, row["attempt_id"]):
                    continue
                if row["state"] in ("running","stopping"):
                    db.execute("UPDATE runs SET state='stopping' WHERE id=?", (row["id"],))
                else:
                    human.discard_turn(db, row["id"])
                    db.execute("UPDATE runs SET state='stopped' WHERE id=?", (row["id"],))
                    tasks.append(db, row["thread"], row["task_id"], row["id"],
                                 dict(type="error", message="步骤已取消或失效。"))
                    cancelled.append(row["id"])
            self.schedule(db, key)
        for run_id in cancelled:
            q.continuations.cancel(run_id)
        q.notify_all()

    def cancel(self, key):
        with self.change(key) as db:
            dag.cancel(db, key)
