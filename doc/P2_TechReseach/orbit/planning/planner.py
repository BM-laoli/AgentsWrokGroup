"""Compile a leader's goal into the same persisted plans used by Collaboration."""
from collections import Counter
import json

import demo
from .. import acceptance, collaboration, routing, tasks
from .build import build_plan
from .decompose import decompose, decompose_files, REQUIRED_TOOLS
from .dependencies import link_files
from .select import choose_member
from .targets import file_scope, target_for


class Planner:
    def __init__(self, scheduler):
        self.scheduler = scheduler

    def _compile(self, db, thread, goal, leader, root, scope, budget, max_repairs):
        q = self.scheduler
        q._check_member(leader)
        group = routing.group(db, thread)
        if group:
            collaboration.check_root(group, root)
            routing.resolve(db, thread, {"id": leader})
        members = group["members"] if group else q.members
        owner = q.members[leader]
        offline = q.offline.copy()
        if leader in offline or not owner.dispatch_enabled:
            raise ValueError("主 Agent 需在线且已配置可委派成员。")
        allowed = set(owner.dispatch_members).intersection(members) - {leader}
        rules = dict(leader=leader, max_repairs=max_repairs, **scope)
        if "filenames" in scope:
            steps = link_files(decompose_files(goal, scope["filenames"]), scope["dependencies"])
            rules["targets"] = {s.key: s.filename for s in steps if REQUIRED_TOOLS[s.kind]}
        else:
            steps = decompose(goal)
        rules["kinds"] = {s.key: s.kind for s in steps}
        rules["kinds"]["summary"] = "summary"
        for step in steps:
            name = target_for(rules, step.key)
            if step.kind == "test" and not name.lower().endswith(".py"):
                raise ValueError("已有本地测试工具需要 Python 文件。")
        minimum = 1 + sum(1 + len(REQUIRED_TOOLS[step.kind]) for step in steps)
        if budget < minimum:
            raise ValueError(f"计划至少需要 {minimum} 次执行决策，当前预算不足。")
        loads = Counter(dict(db.execute(f"""SELECT agent,COUNT(*) FROM runs
                                         WHERE state IN {tasks.ACTIVE} GROUP BY agent""")))
        assignments = {}
        for step in steps:
            name = choose_member(step, q.members, allowed=allowed, offline=offline, loads=loads)
            assignments[step.key] = name
            loads[name] += 1
        nodes = build_plan(goal, steps, assignments, leader=leader)
        return dict(text=goal, nodes=nodes, shared_budget=budget, planner=rules)

    @staticmethod
    def _validate(leader, budget, max_repairs):
        if not isinstance(leader, str) or not leader.strip():
            raise ValueError("请指定主 Agent 的成员 ID。")
        if type(budget) is not int or not 1 <= budget < 2**63:
            raise ValueError("共享预算必须是正整数。")
        if type(max_repairs) is not int or not 0 <= max_repairs <= 2:
            raise ValueError("每个测试步骤可自动返工 0 至 2 轮。")

    def preview(self, thread, goal, *, leader, root=demo.ROOT, filename=None,
                filenames=None, dependencies=None, budget=demo.MAX_CALLS, max_repairs=1):
        """Read-only preview. No runs, group creation, reservations or model calls."""
        self._validate(leader, budget, max_repairs)
        scope = file_scope(root, filename, filenames, dependencies)
        with self.scheduler.tx() as db:
            return self._compile(db, thread, goal, leader, root, scope, budget, max_repairs)

    def submit(self, key, thread, goal, *, leader, root=demo.ROOT, filename=None,
               filenames=None, dependencies=None, budget=demo.MAX_CALLS, max_repairs=1,
               rework_of=None):
        """Bind membership, choose agents and admit the DAG in a single transaction."""
        self._validate(leader, budget, max_repairs)
        scope = file_scope(root, filename, filenames, dependencies)
        q = self.scheduler
        with q.tx() as db:
            old = db.execute("SELECT request,thread FROM plans WHERE id=?", (key,)).fetchone()
            note = acceptance.bind_rework(db, key, old["thread"] if old else thread,
                                          root, rework_of, replay=old is not None)
            if old:
                # A retried request must not select different members because load changed.
                request = json.loads(old["request"])
                rules = request.get("planner", {})
                if (rules.get("leader") != leader or request["text"] != goal or
                        any(rules.get(k) != v for k, v in scope.items()) or
                        request.get("shared_budget") != budget or rules.get("max_repairs") != max_repairs):
                    raise tasks.Conflict("请求编号已被其他计划使用。")
            else:
                request = self._compile(db, thread, goal, leader, root, scope, budget, max_repairs)
                if note:
                    # Feedback is context for the workers, never input to tool selection.
                    for node in request["nodes"]:
                        node["prompt"] += "\n用户退回意见\n" + note
            receipt = q.collaboration._create(db, key, thread, request, root)
        q.notify_all()
        return receipt
