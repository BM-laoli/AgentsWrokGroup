"""Redirect untouched Planner work inside the scheduler's write transaction."""
import json

from .. import dag, routing, tasks
from .decompose import Step
from .select import choose_member


def _replacement(db, scheduler, plan, rules, key, agent):
    if not rules or agent not in scheduler.offline:
        return None
    kind = rules["kinds"].get(key)
    if not kind or kind == "summary":
        return None

    # A plan review binds the entire roster. A tool decision binds its step,
    # including grants reused from another step. Never restart executed work.
    if db.execute("""SELECT 1 FROM human_requests WHERE plan_id=? AND node_id IN ('',?)
                     UNION ALL
                     SELECT 1 FROM plan_jobs j JOIN runs r ON r.task_id=j.task_id
                     JOIN run_policy p ON p.run_id=r.id
                     LEFT JOIN human_grants g ON g.task_id=j.task_id
                     WHERE j.plan_id=? AND j.node_id=?
                       AND (r.wrote OR p.generation>0 OR g.task_id IS NOT NULL) LIMIT 1""",
                  (plan["id"], key, plan["id"], key)).fetchone():
        return None

    leader = rules["leader"]
    owner = scheduler.members.get(leader)
    group = routing.group(db, plan["thread"])
    if (not group or group["root"] != plan["root"] or leader not in group["members"]
            or leader in scheduler.offline or not owner or not owner.dispatch_enabled
            or owner.permissions.mode == "Plan"):
        return None
    # Adding a Plan-mode participant would require a new plan approval.
    allowed = {name for name in owner.dispatch_members if name != leader
               and name in group["members"] and name in scheduler.members
               and scheduler.members[name].permissions.mode != "Plan"}
    loads = dict(db.execute(f"""SELECT agent,COUNT(*) FROM runs
                               WHERE state IN {tasks.ACTIVE} GROUP BY agent"""))
    try:
        return choose_member(Step(key, kind, ""), scheduler.members, allowed=allowed,
                             offline=scheduler.offline, loads=loads)
    except ValueError:
        return None


def _assign(db, plan, key, old, new):
    # Keep plans.request, its admission receipt and the original DAG batch immutable.
    row = db.execute("""UPDATE dag_nodes SET spec=json_set(spec,'$.agent_id',?)
                        WHERE graph_id=? AND node_id=? AND attempt_id IS NULL
                          AND cancelled IS NULL AND json_extract(spec,'$.agent_id')=?
                        RETURNING spec""", (new, plan["id"], key, old)).fetchone()
    if not row:
        raise tasks.Conflict("改派前步骤已失效。")
    tasks.append(db, plan["thread"], plan["id"], None,
                 dict(type="reassign", plan_id=plan["id"], node_id=key,
                      from_agent=old, to_agent=new, reason="offline"))
    return json.loads(row["spec"])


def available(db, scheduler, plan, rules, item):
    """Resolve a newly ready step before the tool gate and dag.claim."""
    key, old = item["node_id"], item["agent_id"]
    new = _replacement(db, scheduler, plan, rules, key, old)
    if not new:
        return item
    return {**item, **_assign(db, plan, key, old, new)}


def rebalance(db, scheduler):
    """Reissue offline assignments through normal scheduling, in queue order."""
    if not scheduler.offline:
        return
    rows = db.execute("""SELECT p.id,p.thread,p.root,json_extract(p.request,'$.planner') AS rules,
                                j.node_id,j.agent_id,j.attempt_id,r.id AS run_id
                         FROM runs r JOIN run_policy q ON q.run_id=r.id
                         JOIN plan_jobs j ON j.task_id=r.task_id AND j.agent_id=r.agent
                         JOIN plans p ON p.id=j.plan_id
                         WHERE r.state='queued' AND r.wrote=0 AND q.generation=0
                           AND r.agent IN (SELECT value FROM json_each(?))
                           AND p.state='waiting' AND json_extract(p.request,'$.planner') IS NOT NULL
                         ORDER BY q.ready_seq""", (json.dumps(list(scheduler.offline)),)).fetchall()
    for row in rows:
        if not dag.valid(db, row["attempt_id"]):
            continue
        key, old = row["node_id"], row["agent_id"]
        new = _replacement(db, scheduler, row, json.loads(row["rules"]), key, old)
        if not new:
            continue
        # No execution means no consumers. Retire the attempt without failing
        # the node, then let schedule rebuild the task, approvals and context.
        dag.revise(db, row["id"], key, "原负责人离线，重新派单。")
        db.execute("UPDATE runs SET state='stopped' WHERE id=?", (row["run_id"],))
        _assign(db, row, key, old, new)
        scheduler.collaboration.schedule(db, row["id"])
