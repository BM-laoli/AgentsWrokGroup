"""R08 durable DAG. Scheduler bridge API (all calls in caller's BEGIN IMMEDIATE).

    prepare(db)
    create(db, graph_id, nodes, *, owner="Atlas", auto_seal=True, batch_id="initial")
    add(db, graph_id, batch_id, nodes)  # both return list of node IDs, replay safe
    # nodes = [{"node_id":"S", "agent_id":"Byte", "prompt":"implement"},
    #          {"node_id":"T", "agent_id":"Pico", "prompt":"test", "depends_on":["S"]}]
    ready(db, graph_id) -> list[dict]  # unclaimed, keys below except attempt_id
    claim(db, graph_id, node_id) -> dict | None  # None if no longer ready
    # keys: graph_id, node_id, agent_id, prompt, inputs (node_id -> artifact), attempt_id
    valid(db, attempt_id) -> bool  # check again before executing queued work
    complete(db, attempt_id, result) -> bool  # any string or JSON artifact
    fail(db, attempt_id, reason) -> bool
    cancel_attempt(db, attempt_id, reason="cancelled") -> bool
    # False on stale/duplicate receipt or contract rejection. Re-scan ready after mutations.
    cancel(db, graph_id, node_id=None, reason="cancelled")  # None cancels whole graph
    describe(db, graph_id) -> dict  # graph_id, owner, state, nodes (list of dicts), ...
    history(db, graph_id, node_id) -> list[dict]  # attempts, original inputs, receipts
    progress(db, attempt_id, detail) -> bool  # informational only
    depend(db, graph_id, node_id, dependency)  # before claim
    wait_for(db, attempt_id, batch_id, nodes)  # suspend and release the worker
    branch(db, attempt_id, batch_id, nodes)  # after success, nodes or pure result -> nodes
    branch_by_threshold(db, attempt_id, batch_id, *, maximum, within, above)
    join_selection(db, attempt_id)  # frozen inputs and other completed candidates
    branch_by_owner(db, attempt_id, batch_id, node, owners)  # trusted component -> stable ID
    revise(db, graph_id, node_id, issue) -> set[str]  # invalidated IDs
    seal(db, graph_id)  # manual delivery when auto_seal=False
    # Graph states: waiting, blocked, review (manual seal), done, cancelled.
    # Node states: waiting, ready, running (claimed), done, failed, blocked, cancelled.

Node options: depends_on (IDs or ID -> version), quorum (default all), retries
(additional attempts), requires (field -> value or required list members),
maximum (field -> inclusive limit), optional (doesn't gate delivery), fallback
(ID of a required validation task whose result is reported on optional failure).
Use auto_seal=False to extend or revise after the last required success.
Enqueue in the SAME transaction as claim. Never commit here. Conflicting
mutations raise ValueError. No knowledge of scheduler tables.
"""
from contextlib import contextmanager
from graphlib import CycleError, TopologicalSorter
import json
from math import isfinite
from uuid import uuid4


def prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS dag_graphs(
        graph_id TEXT PRIMARY KEY, owner TEXT NOT NULL, auto_seal INTEGER NOT NULL,
        state TEXT NOT NULL DEFAULT 'open', reason TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS dag_batches(
        graph_id TEXT, batch_id TEXT, request TEXT NOT NULL, ids TEXT NOT NULL,
        PRIMARY KEY(graph_id,batch_id))""")
    db.execute("""CREATE TABLE IF NOT EXISTS dag_nodes(
        graph_id TEXT, node_id TEXT, spec TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
        issue TEXT, remaining INTEGER NOT NULL, attempt_id TEXT, cancelled TEXT,
        PRIMARY KEY(graph_id,node_id))""")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS dag_current ON dag_nodes(attempt_id)")
    db.execute("""CREATE TABLE IF NOT EXISTS dag_attempts(
        attempt_id TEXT PRIMARY KEY, graph_id TEXT NOT NULL, node_id TEXT NOT NULL,
        revision INTEGER NOT NULL, issue TEXT, sources TEXT NOT NULL, state TEXT NOT NULL,
        result TEXT, reason TEXT, finished INTEGER)""")
    db.execute("""CREATE INDEX IF NOT EXISTS dag_history
                  ON dag_attempts(graph_id,node_id)""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS dag_active
                  ON dag_attempts(graph_id,node_id) WHERE state='running'""")
    db.execute("""CREATE TABLE IF NOT EXISTS dag_receipts(
        seq INTEGER PRIMARY KEY, attempt_id TEXT NOT NULL, kind TEXT NOT NULL,
        detail TEXT NOT NULL, accepted INTEGER NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS dag_log ON dag_receipts(attempt_id)")


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} 必须为非空字符串")
    return value


def _get(rows, key):
    if key not in rows:
        raise ValueError(f"未知节点 {key}")
    return rows[key]


@contextmanager
def _change(db):
    # The bridge can catch a rejected expansion and keep its outer transaction.
    if not db.in_transaction:
        raise ValueError("DAG mutation requires a transaction")
    db.execute("SAVEPOINT dag_change")
    try:
        yield
    except BaseException:
        db.execute("ROLLBACK TO dag_change")
        raise
    finally:
        db.execute("RELEASE dag_change")


def _graph(db, graph_id):
    row = db.execute("SELECT * FROM dag_graphs WHERE graph_id=?", (graph_id,)).fetchone()
    if not row:
        raise ValueError(f"未知任务图 {graph_id}")
    return dict(row)


def _open(db, graph_id):
    if _graph(db, graph_id)["state"] != "open":
        raise ValueError(f"{graph_id} 已封版或取消")


def _spec(raw, graph_id, parent=None):
    """depends_on is a list or {id: version}. quorum counts distinct successes.
    requires checks exact fields or required list members, maximum checks numeric
    bounds. optional failures may name a fallback node with its own contract.
    """
    spec = dict(raw)
    unknown = set(spec) - {"node_id", "agent_id", "prompt", "depends_on", "quorum", "retries",
                           "requires", "maximum", "optional", "fallback", "test_revision"}
    if "test_revision" in spec:
        _text(spec["test_revision"], "test_revision")
    if unknown:
        raise ValueError(f"未知节点参数 {sorted(unknown)}")
    for field in ("node_id", "agent_id", "prompt"):
        _text(spec.get(field), field)
    spec["parent_id"] = parent if parent is not None else graph_id
    deps = spec.get("depends_on", [])
    if not isinstance(deps, (list, dict)):
        raise ValueError("depends_on 应为节点列表或版本映射")
    for key in deps:
        _text(key, "dependency")
    spec["depends_on"] = list(dict.fromkeys(deps))
    spec["versions"] = deps if isinstance(deps, dict) else {}
    spec["extra"] = []
    quorum = spec.get("quorum", len(spec["depends_on"]))
    if type(quorum) is not int or not (int(bool(deps)) <= quorum <= len(spec["depends_on"])):
        raise ValueError("无效的汇合数量")
    retries = spec.setdefault("retries", 0)
    if type(retries) is not int or retries < 0:
        raise ValueError("重试次数必须是非负整数")
    if not isinstance(spec.get("optional", False), bool):
        raise ValueError("optional 必须为布尔值")
    if "fallback" in spec:
        _text(spec["fallback"], "fallback")
        if not spec.get("optional"):
            raise ValueError("只有可选任务可以指定降级方案")
    if not all(isinstance(spec.get(k, {}), dict) for k in ("requires", "maximum")):
        raise ValueError("交付条件必须是字段映射")
    if any(type(v) not in (int, float) for v in spec.get("maximum", {}).values()):
        raise ValueError("上限必须是数字")
    return spec


def _rejection(node, result):
    fields = result if isinstance(result, dict) else {}
    for key, expected in node.get("requires", {}).items():
        value = fields.get(key)
        if isinstance(expected, list):
            # Match scalar contracts. JSON true and 1 are distinct even inside objects.
            present = {_json(v) for v in value} if isinstance(value, list) else set()
            missing = [v for v in expected if _json(v) not in present]
            if missing or not isinstance(value, list):
                return f"{key} 缺少 {missing}"
        elif key not in fields or _json(value) != _json(expected):
            return f"{key} 需要 {expected}"
    for key, limit in node.get("maximum", {}).items():
        value = fields.get(key)
        if type(value) not in (int, float) or value > limit:
            return f"{key} 必须 ≤ {limit}"
    return None


def _join(node, nodes):
    """Pick by durable completion order, independent of delivery/replay order."""
    deps = node["depends_on"]
    need = node.get("quorum", len(deps))
    passed, errors = set(), {}
    for key in dict.fromkeys(deps + node["extra"]):
        src = nodes[key]
        if src["state"] == "done":
            output = src["result"]
            version = output.get("version") if isinstance(output, dict) else output
            if key in node["versions"] and _json(version) != _json(node["versions"][key]):
                errors[key] = f"需要版本 {node['versions'][key]}，当前 {version}"
            else:
                passed.add(key)
        elif src["state"] in ("failed", "cancelled", "blocked"):
            errors[key] = src["reason"]
    winners = sorted(passed.intersection(deps), key=lambda k: nodes[k]["finished"])
    extra = node["extra"]
    if len(winners) >= need and passed.issuperset(extra):
        chosen = winners[:need] + extra
        node.update(state="ready", sources={k: nodes[k]["attempt_id"] for k in chosen})
    elif len(deps) - len(errors.keys() & deps) < need or errors.keys() & extra:
        node.update(state="blocked", reason=", ".join(f"{k}: {v}" for k, v in errors.items()))
    else:
        node["state"] = "waiting"


def _inputs(db, sources, nodes=None):
    # A cancelled consumer can outlive the revision it actually read.
    return {key: (nodes[key]["result"] if nodes is not None and nodes[key]["attempt_id"] == source
                  else json.loads(_attempt(db, source)["result"]))
            for key, source in sources.items()}


def _nodes(db, graph_id):
    # The current attempt pointer and its immutable input IDs are the durable
    # facts. Derive readiness also on restart, without a notification counter.
    rows = db.execute("""SELECT n.*, a.state,a.result,a.reason,a.finished,a.sources
                         FROM dag_nodes n LEFT JOIN dag_attempts a USING(attempt_id)
                         WHERE n.graph_id=? ORDER BY n.rowid""", (graph_id,))
    nodes, edges = {}, {}
    for row in rows:
        n = dict(row)
        n.update(json.loads(n.pop("spec")))
        key = n["node_id"]
        n["result"] = json.loads(n["result"]) if n["result"] is not None else None
        n["sources"] = json.loads(n["sources"] or "{}")
        if n["cancelled"] is not None:
            n.update(state="cancelled", reason=n["cancelled"])
        nodes[key] = n
        edges[key] = n["depends_on"] + n["extra"]
    try:
        order = list(TopologicalSorter(edges).static_order())
    except CycleError as exc:
        raise ValueError("循环依赖 " + " → ".join(exc.args[1])) from None
    for key in order:
        node = _get(nodes, key)
        if "decision" in node:
            source, selected = node["decision"]
            if nodes[source]["attempt_id"] != selected:
                node.update(state="cancelled", reason="决策依据已过期", retired=True)
        if "fallback" in node:
            fallback = _get(nodes, node["fallback"])
            if fallback is node or fallback.get("optional"):
                raise ValueError("降级方案必须由独立的必需节点验证")
        if not node["state"]:
            _join(node, nodes)
        if node["remaining"] < node["retries"] and node["state"] == "ready":
            last = db.execute("""SELECT reason FROM dag_attempts
                                 WHERE graph_id=? AND node_id=? AND revision=? AND state='failed'
                                 ORDER BY rowid DESC LIMIT 1""", (graph_id, key, node["revision"])).fetchone()
            node["reason"] = last["reason"]
        node["inputs"] = _inputs(db, node["sources"], nodes)
    return nodes


def describe(db, graph_id):
    graph = _graph(db, graph_id)
    nodes = _nodes(db, graph_id)
    blockers, degraded, pending = {}, {}, []
    for key, node in nodes.items():
        state = node["state"]
        if node.get("retired"):
            continue
        if node.get("optional"):
            if "fallback" not in node:
                continue
            if state in ("failed", "cancelled"):
                other = nodes[node["fallback"]]
                if other.get("retired"):
                    blockers[key] = f"降级方案 {other['node_id']} 已失效"
                    continue
                degraded[key] = dict(reason=node["reason"], fallback=other["node_id"],
                                     result=other["result"] if other["state"] == "done" else None)
                continue
        if state in ("blocked", "failed", "cancelled"):
            blockers[key] = node["reason"]
        elif state != "done":
            pending.append(key)
    if graph["state"] == "open":
        graph["state"] = "blocked" if blockers else "waiting" if pending else "review"
    return dict(graph, nodes=list(nodes.values()), blockers=blockers, pending=pending,
                degraded=degraded)


def _seal(db, graph_id, *, manual=False):
    graph = describe(db, graph_id)
    if graph["state"] == "review" and (manual or graph["auto_seal"]):
        db.execute("UPDATE dag_graphs SET state='done' WHERE graph_id=?", (graph_id,))
    elif manual and graph["state"] != "done":
        raise ValueError(f"{graph_id} 尚不满足交付条件")


def seal(db, graph_id):
    _seal(db, graph_id, manual=True)


def _batch(db, graph_id, batch_id, nodes, *, initial=None, parent=None, decision=None):
    _text(batch_id, "batch_id")
    request = _json([initial, parent, decision, nodes])
    old = db.execute("SELECT * FROM dag_batches WHERE graph_id=? AND batch_id=?",
                     (graph_id, batch_id)).fetchone()
    if old:
        if old["request"] != request:
            raise ValueError(f"批次 {batch_id} 与原提交冲突")
        return json.loads(old["ids"])
    if not nodes:
        raise ValueError("批次不能为空")
    with _change(db):
        if initial:
            if db.execute("SELECT 1 FROM dag_graphs WHERE graph_id=?", (graph_id,)).fetchone():
                raise ValueError(f"{graph_id} 已存在")
            db.execute("INSERT INTO dag_graphs(graph_id,owner,auto_seal) VALUES(?,?,?)",
                       (graph_id, *initial))
        _open(db, graph_id)
        parent_id = None
        if parent:
            if not valid(db, parent):
                raise ValueError("父尝试已过期")
            parent_id = _attempt(db, parent)["node_id"]
        existing = _nodes(db, graph_id)
        selection = existing[parent_id].get("decision") if parent else None
        if decision:
            source = _attempt(db, decision)["node_id"]
            current = existing[source]
            if current["attempt_id"] != decision or current["state"] != "done":
                raise ValueError("决策依据已过期")
            selection = [source, decision]
        ids = []
        for raw in nodes:
            spec = _spec(raw, graph_id, parent_id)
            key = spec["node_id"]
            if key in existing or key in ids:
                raise ValueError(f"节点 {key} 已存在")
            if selection:
                spec["decision"] = selection
                spec["extra"].append(selection[0])
            db.execute("""INSERT INTO dag_nodes(graph_id,node_id,spec,remaining)
                          VALUES(?,?,?,?)""", (graph_id, key, _json(spec), spec["retries"]))
            ids.append(key)
        if parent:
            _extend(db, graph_id, parent_id, ids)
            db.execute("UPDATE dag_attempts SET state='suspended' WHERE attempt_id=?", (parent,))
            db.execute("UPDATE dag_nodes SET attempt_id=NULL WHERE attempt_id=?", (parent,))
        _seal(db, graph_id)  # validates endpoints and cycles before releasing savepoint
        db.execute("INSERT INTO dag_batches VALUES(?,?,?,?)",
                   (graph_id, batch_id, request, _json(ids)))
        return ids


def create(db, graph_id, nodes, *, owner="Atlas", auto_seal=True, batch_id="initial"):
    _text(graph_id, "graph_id")
    _text(owner, "owner")
    if type(auto_seal) is not bool:
        raise ValueError("auto_seal 必须为布尔值")
    return _batch(db, graph_id, batch_id, nodes, initial=(owner, auto_seal))


def add(db, graph_id, batch_id, nodes):
    return _batch(db, graph_id, batch_id, nodes)


def branch(db, attempt_id, batch_id, nodes):
    """Submit the chosen path only. Each step also receives the decision artifact.
    Use auto_seal=False for graphs that grow after their last step completes.
    Revising the decision retires that path. Submit new IDs for its replacement.
    """
    attempt = _attempt(db, attempt_id)
    graph_id = attempt["graph_id"]
    if callable(nodes):
        current = _nodes(db, graph_id)[attempt["node_id"]]
        if current["attempt_id"] != attempt_id or current["state"] != "done":
            raise ValueError("决策依据已过期")
        nodes = nodes(current["result"])
    return _batch(db, graph_id, batch_id, nodes, decision=attempt_id)


def branch_by_threshold(db, attempt_id, batch_id, *, maximum, within, above):
    """Compare the committed measurement, including equality in the passing path."""
    def select(value):
        for number in (value, maximum):
            if type(number) is not int and not (type(number) is float and isfinite(number)):
                raise ValueError("测量值和上限必须是有限数值。")
        return above if value > maximum else within

    return branch(db, attempt_id, batch_id, select)


def branch_by_owner(db, attempt_id, batch_id, node, owners):
    """Bind one branch to the registered owner of the recorded component."""
    def assign(report):
        component = report.get("component") if isinstance(report, dict) else None
        if not isinstance(component, str) or component not in owners:
            raise ValueError("故障组件未绑定负责人，需先分诊。")
        return [dict(node, agent_id=owners[component])]

    return branch(db, attempt_id, batch_id, assign)


def wait_for(db, attempt_id, batch_id, nodes):
    """End a worker turn. Resume with a fresh attempt after all children pass."""
    graph_id = _attempt(db, attempt_id)["graph_id"]
    return _batch(db, graph_id, batch_id, nodes, parent=attempt_id)


def _extend(db, graph_id, node_id, keys):
    args = graph_id, node_id
    spec = json.loads(db.execute("SELECT spec FROM dag_nodes WHERE graph_id=? AND node_id=?",
                                 args).fetchone()[0])
    deps = spec["depends_on"]
    all_required = spec.get("quorum", len(deps)) == len(deps)
    for key in keys:
        # A quorum candidate need not win, but depend() makes it mandatory.
        if key not in spec["extra"] and not (all_required and key in deps):
            spec["extra"].append(key)
    db.execute("UPDATE dag_nodes SET spec=? WHERE graph_id=? AND node_id=?", (_json(spec), *args))


def depend(db, graph_id, node_id, dependency):
    """Add a mandatory predecessor before dispatch."""
    _text(dependency, "dependency")
    with _change(db):
        _open(db, graph_id)
        node = _get(_nodes(db, graph_id), node_id)
        if node["attempt_id"] or node["state"] == "cancelled":
            raise ValueError("该节点已领取或取消")
        _extend(db, graph_id, node_id, [dependency])
        _nodes(db, graph_id)


def ready(db, graph_id):
    if _graph(db, graph_id)["state"] != "open":
        return []
    return [n for n in _nodes(db, graph_id).values() if n["state"] == "ready"]


def claim(db, graph_id, node_id):
    if _graph(db, graph_id)["state"] != "open":
        return None
    node = _get(_nodes(db, graph_id), node_id)
    if node["state"] != "ready":
        return None
    key = uuid4().hex
    db.execute("""INSERT INTO dag_attempts
                  (attempt_id,graph_id,node_id,revision,issue,sources,state)
                  VALUES(?,?,?,?,?,?,'running')""",
               (key, graph_id, node_id, node["revision"], node["issue"], _json(node["sources"])))
    db.execute("UPDATE dag_nodes SET attempt_id=? WHERE graph_id=? AND node_id=?",
               (key, graph_id, node_id))
    return dict(node, state="running", attempt_id=key, reason=None)


def _attempt(db, attempt_id):
    row = db.execute("SELECT * FROM dag_attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
    if not row:
        raise ValueError(f"未知尝试 {attempt_id}")
    return row


def join_selection(db, attempt_id):
    """Only a claimed join fixes its sources. Pending candidates have not lost."""
    attempt = _attempt(db, attempt_id)
    nodes = _nodes(db, attempt["graph_id"])
    join = nodes[attempt["node_id"]]
    if join["attempt_id"] != attempt_id or join["state"] not in ("running", "done"):
        raise ValueError("汇合尝试已经失效。")
    sources = join["sources"]
    unused = [k for k in join["depends_on"] if k not in sources and nodes[k]["state"] == "done"]
    return dict(selected=list(sources), unselected=unused)


def valid(db, attempt_id):
    return db.execute("""SELECT 1 FROM dag_attempts a JOIN dag_nodes n USING(attempt_id)
                         JOIN dag_graphs g ON g.graph_id=n.graph_id
                         WHERE a.attempt_id=? AND a.state='running' AND n.revision=a.revision
                         AND n.cancelled IS NULL AND g.state!='cancelled'""",
                      (attempt_id,)).fetchone() is not None


def _log(db, attempt_id, kind, detail, accepted):
    return db.execute("""INSERT INTO dag_receipts(attempt_id,kind,detail,accepted)
                         VALUES(?,?,?,?)""", (attempt_id, kind, _json(detail), accepted)).lastrowid


def progress(db, attempt_id, detail):
    """Record an operation/message without satisfying any dependency."""
    _attempt(db, attempt_id)
    active = valid(db, attempt_id)
    _log(db, attempt_id, "progress", detail, active)
    return active


def _finish(db, attempt_id, state, detail, *, retryable=True):
    attempt = _attempt(db, attempt_id)
    if not valid(db, attempt_id):
        _log(db, attempt_id, state, detail, False)
        return False
    graph_id, key = attempt["graph_id"], attempt["node_id"]
    node = _nodes(db, graph_id)[key]
    success = state == "done"
    reason = _rejection(node, detail) if success else _text(detail, "reason")
    accepted = not success or reason is None
    seq = _log(db, attempt_id, state, detail, accepted)
    if not accepted:
        state = "failed"
    db.execute("""UPDATE dag_attempts SET state=?,reason=?,result=?,finished=?
                  WHERE attempt_id=?""",
               (state, reason, _json(detail) if success else None, seq, attempt_id))
    if state == "failed" and retryable and node["remaining"]:
        db.execute("""UPDATE dag_nodes SET attempt_id=NULL,remaining=remaining-1
                      WHERE attempt_id=?""", (attempt_id,))
    if state == "cancelled":
        db.execute("UPDATE dag_nodes SET cancelled=? WHERE attempt_id=?", (reason, attempt_id))
    _seal(db, graph_id)
    return accepted


def complete(db, attempt_id, result, *, retryable=True):
    return _finish(db, attempt_id, "done", result, retryable=retryable)


def fail(db, attempt_id, reason, *, retryable=True):
    return _finish(db, attempt_id, "failed", reason, retryable=retryable)


def cancel_attempt(db, attempt_id, reason="cancelled"):
    return _finish(db, attempt_id, "cancelled", reason)


def cancel(db, graph_id, node_id=None, reason="cancelled"):
    _text(reason, "reason")
    if _graph(db, graph_id)["state"] == "cancelled":
        return False
    _open(db, graph_id)
    nodes = _nodes(db, graph_id)
    if node_id is not None:
        node = _get(nodes, node_id)
        if node["state"] in ("done", "cancelled", "failed"):
            return False
    for key, node in nodes.items():
        if (node_id is None or key == node_id) and node["state"] not in ("done", "failed", "cancelled"):
            if node["state"] == "running":
                db.execute("""UPDATE dag_attempts SET state='cancelled',reason=?
                              WHERE attempt_id=?""", (reason, node["attempt_id"]))
            db.execute("UPDATE dag_nodes SET cancelled=? WHERE graph_id=? AND node_id=?",
                       (reason, graph_id, key))
    if node_id is None:
        db.execute("UPDATE dag_graphs SET state='cancelled',reason=? WHERE graph_id=?",
                   (reason, graph_id))
    else:
        _seal(db, graph_id)
    return True


def revise(db, graph_id, node_id, issue, *, ordered=False):
    """Invalidate actual consumers. Optionally return IDs in dependency order."""
    _open(db, graph_id)
    _text(issue, "issue")
    nodes = _nodes(db, graph_id)
    if _get(nodes, node_id)["state"] == "cancelled":
        raise ValueError("已取消节点不能修订")
    # Ready nodes have only prospective inputs. Suspended and retrying nodes
    # have released their attempt pointer but already consumed a snapshot.
    last = {r["node_id"]: r for r in db.execute("""
        SELECT a.node_id,a.attempt_id,a.sources FROM dag_nodes n
        JOIN dag_attempts a ON a.rowid=(
            SELECT rowid FROM dag_attempts
            WHERE graph_id=n.graph_id AND node_id=n.node_id AND revision=n.revision
            ORDER BY rowid DESC LIMIT 1)
        WHERE n.graph_id=?""", (graph_id,))}
    consumed = {k: json.loads(last[k]["sources"]) if k in last else {} for k in nodes}
    affected = {}
    for key in TopologicalSorter(consumed).static_order():
        n = nodes[key]
        if n["state"] == "cancelled":
            continue
        if key != node_id and not any(source in affected for source in consumed[key]):
            continue
        affected[key] = None
        if n["state"] == "running":
            db.execute("UPDATE dag_attempts SET state='superseded',reason=? WHERE attempt_id=?",
                       (issue, n["attempt_id"]))
        if key in last:
            _log(db, last[key]["attempt_id"], "revised", issue, True)
        db.execute("""UPDATE dag_nodes SET revision=revision+1,issue=?,remaining=?,attempt_id=NULL
                      WHERE graph_id=? AND node_id=?""", (issue, n["retries"], graph_id, key))
    return tuple(affected) if ordered else set(affected)


def history(db, graph_id, node_id):
    """Return attempts with their original snapshots and all receipts, including stale ones."""
    rows = db.execute("""SELECT a.*,n.attempt_id IS a.attempt_id AS current
                         FROM dag_attempts a JOIN dag_nodes n USING(graph_id,node_id)
                         WHERE a.graph_id=? AND a.node_id=? ORDER BY a.rowid""", (graph_id, node_id))
    result = []
    for row in rows:
        item = dict(row)
        item["result"] = json.loads(row["result"] or "null")
        item["sources"] = json.loads(row["sources"])
        item["inputs"] = _inputs(db, item["sources"])
        logs = db.execute("SELECT * FROM dag_receipts WHERE attempt_id=? ORDER BY seq",
                          (row["attempt_id"],))
        item["receipts"] = [dict(r, detail=json.loads(r["detail"])) for r in logs]
        result.append(item)
    return result
