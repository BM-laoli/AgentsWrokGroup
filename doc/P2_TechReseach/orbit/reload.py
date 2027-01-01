"""Explicit, scheduler-local reload of a complete agent roster."""
from threading import Event

from .recovery import open_existing
from .registry import load_registry, rebind_member
from .tasks import ACTIVE, Conflict


def _check_idle(q, changed):
    # A reply target or downstream assignment may not have a run of its own yet.
    with open_existing(q.store.path) as db:
        rows = db.execute(f"""SELECT r.agent, p.reply_from FROM runs r
            JOIN run_policy p ON p.run_id=r.id WHERE r.state IN {ACTIVE}
            UNION ALL
            SELECT g.owner, json_extract(n.spec,'$.agent_id') FROM dag_graphs g
            JOIN dag_nodes n USING(graph_id) WHERE g.state='open' AND n.cancelled IS NULL""")
        for row in rows:
            for name in row:
                if name in changed:
                    raise Conflict(f"成员 {name} 仍有活动任务或分工，暂不能更改定义。")


def reload_agents(q, path):
    """Allow additions, idle member updates and live capacity changes."""
    if path is None or str(path).replace("\\", "/").startswith("//") or "://" in str(path):
        raise ValueError("请指定本地成员配置文件。")
    registry = load_registry(path)
    with q._lifecycle, q._claim_guard, q._writer:
        if q.stopping.is_set():
            raise Conflict("调度器正在关闭，不能重载成员。")
        # Retained workers may claim again, even after shrinking to fewer slots.
        if q.members.keys() - registry.members.keys():
            raise Conflict("热重载不能删除成员或更改已有成员 ID。")
        if registry.profiles != q.limits._sources:
            raise Conflict("热重载不能更改 profile 绑定。")

        members = registry.members.copy()
        for name, old in q.members.items():
            members[name] = rebind_member(old, members[name])
        changed = {name for name, old in q.members.items() if members[name] is not old}
        if changed:
            _check_idle(q, changed)

        # notify_all can iterate concurrently. Keep the old map and signals usable.
        wake = q.wake.copy()
        extra = []
        for name, count in registry.capacities.items():
            slots = wake.get(name, [])
            if count > len(slots):
                added = [Event() for _ in range(count - len(slots))]
                wake[name] = slots + added
                extra.extend((name, signal) for signal in added)

        q.wake, q.capacities, q.members = wake, registry.capacities, members
        if q.workers:
            for name, signal in extra:
                q._spawn(name, signal)
    q.notify_all()
