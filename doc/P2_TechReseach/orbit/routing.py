"""R07 bridge API. Caller owns BEGIN IMMEDIATE and commit. Use sqlite3.Row.

prepare(db)
configure(db, thread, root, members, *, user="林一", project_skills=(), global_skills=())
    Replace agent roster {agent_id: display_name}. Removing a member revokes
    unfinished deliveries in this group. User is added separately.
group(db, thread) -> dict(thread, root, user, members, ...) or None
resolve(db, thread, to, *, sender=None) -> stable ID (including user).
    to = ID or name or @name or {"id": ID}. sender is trusted ID for self check.
send(db, thread, request_id, text, targets, *, actor=None, task_id=None,
     kind="task", reply_to=None, question_id=None, version=None, claimed_sender=None,
     client_time=None)
    actor defaults to trusted user, task_id defaults to request_id.
    targets = one ID/name, list of IDs/names, or {agent_id: individual_work}.
    Returns dict(message_id=int, thread, request_id, task_id, sender, text, kind,
                 deliveries=[dict(agent_id, name, work, state, reason, ...)], ...).
    Same request in thread returns same IDs and current state. Queue only 'ready'
    deliveries, once per (message_id, agent_id) in the host's mapping table.
    Use task/question/answer for work, notice/log for display and final for
    user delivery. Questions and answers require a matching task and question_id.
message(db, message_id) -> same dict
check(db, thread, agent_id, message_id=None) -> None if eligible, else reason str.
    With message_id, marks revoked delivery 'undeliverable'. Safe on repeated
    queue claims. Host owns run claiming and can call check without message_id
    for later hops. No state change on success.
claim(db, thread, agent_id, message_id) -> model input dict or None
    Rechecks eligibility, transitions ready to running once. On host requeue
    check still succeeds for running, claim does not issue a second input.
ack(db, message_id, agent_id, result=None) -> bool (first confirmation True)
    On successful completion. Idempotent. Rejections raise RoutingError(ValueError).
fail(db, message_id, agent_id, reason) -> bool, for transient failures only.
retry(db, message_id) -> list of newly ready deliveries.
withdraw(db, message_id, agent_id, reason) -> bool, True only on first cancellation.
"""

from hashlib import sha256
import json
from pathlib import Path


class RoutingError(ValueError):
    """An invalid envelope must never create a partial delivery."""


def prepare(db):
    # executescript would commit the host transaction.
    db.execute("""CREATE TABLE IF NOT EXISTS routing_groups(
        thread TEXT PRIMARY KEY, root TEXT NOT NULL, user TEXT NOT NULL,
        members TEXT NOT NULL, project_skills TEXT NOT NULL, global_skills TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS routing_messages(
        message_id INTEGER PRIMARY KEY, thread TEXT NOT NULL, request_id TEXT NOT NULL,
        task_id TEXT NOT NULL, version TEXT, sender TEXT NOT NULL, text TEXT NOT NULL,
        kind TEXT NOT NULL, reply_to INTEGER REFERENCES routing_messages(message_id),
        question_id TEXT, client_time TEXT, envelope TEXT NOT NULL,
        UNIQUE(thread, request_id))""")
    db.execute("""CREATE INDEX IF NOT EXISTS routing_feed ON routing_messages(thread,message_id)""")
    db.execute("""CREATE INDEX IF NOT EXISTS routing_context
                  ON routing_messages(thread,task_id,message_id)""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS routing_questions
                  ON routing_messages(thread,task_id,kind,question_id)
                  WHERE question_id IS NOT NULL""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS routing_answers
                  ON routing_messages(reply_to) WHERE kind='answer'""")
    db.execute("""CREATE TABLE IF NOT EXISTS routing_deliveries(
        message_id INTEGER NOT NULL REFERENCES routing_messages(message_id),
        agent_id TEXT NOT NULL, name TEXT NOT NULL, work TEXT NOT NULL,
        state TEXT NOT NULL, reason TEXT, result TEXT, is_read INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(message_id,agent_id))""")
    db.execute("""CREATE INDEX IF NOT EXISTS routing_ready ON routing_deliveries(message_id)
                  WHERE state='ready'""")
    db.execute("""CREATE TABLE IF NOT EXISTS routing_errors(
        thread TEXT, task_id TEXT, request_id TEXT, actor TEXT, reason TEXT)""")


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _required(value, field):
    if not isinstance(value, str) or not value.strip():
        raise RoutingError(f"{field}必须为非空字符串")
    return value


def _revocation_reason(thread, agent_id):
    return f"{agent_id} 不在群 {thread} 内，无法投递"


def configure(db, thread, root, members, *, user="林一", project_skills=(), global_skills=()):
    """Trusted configuration. Project skills are relative to root. Global paths
    are an explicit allowlist. A thread stays bound to its original project.
    """
    _required(thread, "群 ID")
    _required(user, "用户 ID")
    root = Path(root).resolve()
    roster = {_required(k, "成员 ID"): _required(v, "显示名") for k, v in members.items()}
    if user in roster:
        raise RoutingError("用户与 Agent 不能共用 ID")
    local = []
    for path in project_skills:
        resolved = (root / path).resolve()
        if not resolved.is_relative_to(root):
            raise RoutingError("项目 Skill 超出工程目录")
        local.append(str(resolved))
    # The host also registers global skills by name (e.g. timer-check).
    allowed = [_required(str(path), "全局 Skill") for path in global_skills]
    old = group(db, thread)
    if old and (Path(old["root"]) != root or old["user"] != user):
        raise RoutingError("更换工程或用户需使用新群")
    db.execute("""INSERT INTO routing_groups VALUES (?,?,?,?,?,?)
                  ON CONFLICT(thread) DO UPDATE SET members=excluded.members,
                  project_skills=excluded.project_skills,global_skills=excluded.global_skills""",
               (thread, str(root), user, _json(roster), _json(local), _json(allowed)))
    # A removal and rejoin can both happen before the next queue check.
    if old:
        for agent_id in old["members"].keys() - roster.keys():
            db.execute("""UPDATE routing_deliveries SET state='undeliverable',reason=?
                          WHERE agent_id=? AND state IN ('ready','running','retryable')
                            AND message_id IN (SELECT message_id FROM routing_messages WHERE thread=?)""",
                       (_revocation_reason(thread, agent_id), agent_id, thread))


def group(db, thread):
    row = db.execute("SELECT * FROM routing_groups WHERE thread=?", (thread,)).fetchone()
    if row is None:
        return None
    info = dict(row)
    for key in ("members", "project_skills", "global_skills"):
        info[key] = json.loads(info[key])
    return info


def _room(db, thread):
    info = group(db, thread)
    if not info:
        raise RoutingError(f"未配置群 {thread}")
    return info


def _resolve(info, to, sender):
    roster = info["members"]
    user = info["user"]
    if sender is not None and sender != user and sender not in roster:
        raise RoutingError(f"发送人 {sender} 不在群内")
    if isinstance(to, dict) and set(to) == {"id"}:
        target = _required(to["id"], "收件人 ID")
    else:
        token = _required(to, "收件人").strip()
        if token.startswith(("@", "＠")) or (token != user and token not in roster):
            name = token.lstrip("@＠")
            matches = [key for key, display in roster.items() if display == name]
            if name == user:
                matches.append(user)
            if len(matches) > 1:
                raise RoutingError(f"同名成员 {name}，请指定唯一 ID")
            if not matches:
                raise RoutingError(f"收件人 {name} 不在群内")
            target = matches[0]
        else:
            target = token
    if target != user and target not in roster:
        raise RoutingError(f"收件人 {target} 不在群内")
    if sender == target:
        raise RoutingError(f"不能给自己派单: {target}")
    return target


def resolve(db, thread, to, *, sender=None):
    return _resolve(_room(db, thread), to, sender)


def _targets(targets, text):
    if isinstance(targets, str):
        targets = [targets]
    if isinstance(targets, dict):
        # Work maps are keyed by stable IDs, even if a display name matches.
        pairs = [({"id": key}, work) for key, work in targets.items()]
    elif isinstance(targets, (list, tuple)):
        pairs = [(to, text) for to in targets]
    else:
        raise RoutingError("请指定结构化收件人")
    for to, work in pairs:
        if isinstance(to, dict) and set(to) == {"id"}:
            _required(to["id"], "收件人 ID")
        else:
            _required(to, "收件人")
        _required(work, "任务内容")
    return pairs


def _validate_link(db, thread, task_id, version, sender, recipients, kind, reply_to, question_id):
    if kind in ("question", "answer"):
        _required(question_id, "问题编号")
        if len(recipients) != 1:
            raise RoutingError("问题和答复必须指定唯一收件人")
        question = db.execute("""SELECT * FROM routing_messages
            WHERE thread=? AND task_id=? AND kind='question' AND question_id=?""",
                              (thread, task_id, question_id)).fetchone()
        if kind == "question":
            if question:
                raise RoutingError("问题编号已使用")
        else:
            if not question or question["sender"] not in recipients:
                raise RoutingError("答复与原问题不匹配")
            if reply_to is not None and reply_to != question["message_id"]:
                raise RoutingError("答复引用了错误的问题")
            reply_to = question["message_id"]
            if not db.execute("""SELECT 1 FROM routing_deliveries
                    WHERE message_id=? AND agent_id=?
                      AND state NOT IN ('cancelled','undeliverable')""", (reply_to, sender)).fetchone():
                raise RoutingError("发件人无权回答该问题")
            if db.execute("""SELECT 1 FROM routing_messages
                    WHERE kind='answer' AND reply_to=?""", (reply_to,)).fetchone():
                raise RoutingError("该问题已有答复")
    elif question_id is not None:
        raise RoutingError("仅问题与答复可使用问题编号")
    if reply_to is not None:
        if not db.execute("""SELECT 1 FROM routing_messages
                WHERE message_id=? AND thread=? AND task_id=? AND version IS ?""",
                (reply_to, thread, task_id, version)).fetchone():
            raise RoutingError("引用消息不属于当前任务或版本")
    return reply_to


def send(db, thread, request_id, text, targets, *, actor=None, task_id=None,
         kind="task", reply_to=None, question_id=None, version=None, claimed_sender=None,
         client_time=None):
    """Only trusted code supplies actor, thread, task and version. Validate all
    targets before writing. Compare retries before resolving mutable names.
    """
    info = _room(db, thread)
    user, roster = info["user"], info["members"]
    sender = user if actor is None else _required(actor, "发送人")
    if claimed_sender is not None and claimed_sender != sender:
        raise RoutingError("不能伪造发件人")
    if sender != user and sender not in roster:
        raise RoutingError(f"发送人 {sender} 不在群内")
    _required(request_id, "请求编号")
    task_id = request_id if task_id is None else _required(task_id, "任务编号")
    if version is not None:
        _required(version, "版本")
    _required(text, "正文")
    if kind not in ("task", "question", "answer", "notice", "log", "final"):
        raise RoutingError("未知消息类型")
    # Validate before hashing or inferring a question link (True == 1 == 1.0).
    if reply_to is not None and (type(reply_to) is not int or not 0 < reply_to < 2**63):
        raise RoutingError("引用消息编号无效")
    pairs = _targets(targets, text)
    if not pairs and kind not in ("notice", "log"):
        raise RoutingError("请指定收件人")
    # A mapping's insertion order is irrelevant on replay. Never keep another
    # copy of the body per target in the idempotency key.
    spec = [sender, task_id, version, text, kind, targets, reply_to, question_id]
    envelope = sha256(_json(spec).encode("utf8")).hexdigest()
    old = db.execute("""SELECT message_id,envelope FROM routing_messages
                        WHERE thread=? AND request_id=?""", (thread, request_id)).fetchone()
    if old:
        if old["envelope"] != envelope:
            raise RoutingError("请求编号已被其他消息使用")
        return message(db, old["message_id"])

    recipients = {}
    for to, work in pairs:
        target = _resolve(info, to, sender)
        if recipients.setdefault(target, work) != work:
            raise RoutingError(f"{target} 的任务内容冲突")
    if kind == "final" and set(recipients) != {user}:
        raise RoutingError("最终交付只能发送给用户")
    reply_to = _validate_link(db, thread, task_id, version, sender, recipients,
                              kind, reply_to, question_id)
    mid = db.execute("""INSERT INTO routing_messages
        (thread,request_id,task_id,version,sender,text,kind,reply_to,question_id,client_time,envelope)
        VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (thread, request_id, task_id, version, sender, text, kind, reply_to, question_id,
         client_time, envelope)).lastrowid
    for target, work in recipients.items():
        wake = target != user and kind in ("task", "question", "answer")
        db.execute("""INSERT INTO routing_deliveries(message_id,agent_id,name,work,state)
                      VALUES (?,?,?,?,?)""",
                   (mid, target, roster.get(target, user), work, "ready" if wake else "delivered"))
    return message(db, mid)


def _delivery(row):
    item = dict(row)
    if item["result"] is not None:
        item["result"] = json.loads(item["result"])
    return item


def message(db, message_id):
    row = db.execute("SELECT * FROM routing_messages WHERE message_id=?", (message_id,)).fetchone()
    if row is None:
        raise RoutingError("消息不存在")
    msg = dict(row)
    del msg["envelope"]
    items = db.execute("""SELECT * FROM routing_deliveries
                          WHERE message_id=? ORDER BY rowid""", (message_id,))
    msg["deliveries"] = [_delivery(item) for item in items]
    msg["all_delivered"] = all(d["state"] in ("acked", "delivered") for d in msg["deliveries"])
    return msg


def history(db, thread, after=0):
    """Use the last message_id as an exclusive cursor for incremental clients."""
    rows = db.execute("""SELECT message_id FROM routing_messages
                         WHERE thread=? AND message_id>? ORDER BY message_id""", (thread, after))
    return [message(db, row["message_id"]) for row in rows]


def ready(db, thread):
    rows = db.execute("""SELECT d.*,m.task_id,m.sender,m.kind,m.version,m.question_id
                         FROM routing_deliveries d JOIN routing_messages m USING(message_id)
                         WHERE m.thread=? AND d.state='ready' ORDER BY d.message_id,d.rowid""",
                      (thread,))
    return [_delivery(row) for row in rows]


def check(db, thread, agent_id, message_id=None):
    if message_id is not None:
        item = db.execute("""SELECT d.state,d.reason FROM routing_deliveries d
                             JOIN routing_messages m USING(message_id)
                             WHERE m.thread=? AND d.message_id=? AND d.agent_id=?""",
                          (thread, message_id, agent_id)).fetchone()
        if not item:
            return "本群中没有此投递"
        if item["state"] in ("undeliverable", "cancelled"):
            return item["reason"]
        if item["state"] not in ("ready", "running"):
            return "投递不在可执行状态"
    info = group(db, thread)
    if info and agent_id in info["members"]:
        return None
    reason = _revocation_reason(thread, agent_id)
    if message_id is not None:
        db.execute("""UPDATE routing_deliveries SET state='undeliverable',reason=?
                      WHERE message_id=? AND agent_id=?""", (reason, message_id, agent_id))
    return reason


def ack(db, message_id, agent_id, result=None):
    return bool(db.execute("""UPDATE routing_deliveries SET state='acked',result=?,reason=NULL
                              WHERE message_id=? AND agent_id=? AND state IN ('ready','running')""",
                           (_json(result), message_id, agent_id)).rowcount)


def fail(db, message_id, agent_id, reason):
    """Mark an unconfirmed delivery for explicit retry."""
    return bool(db.execute("""UPDATE routing_deliveries SET state='retryable',reason=?
                              WHERE message_id=? AND agent_id=? AND state IN ('ready','running')""",
                           (_required(reason, "失败原因"), message_id, agent_id)).rowcount)


def withdraw(db, message_id, agent_id, reason):
    """Cancel one unfinished delivery. The host owns stopping any active run."""
    return bool(db.execute("""UPDATE routing_deliveries SET state='cancelled',reason=?
                              WHERE message_id=? AND agent_id=?
                                AND state IN ('ready','running','retryable')""",
                           (_required(reason, "撤销原因"), message_id, agent_id)).rowcount)


def retry(db, message_id):
    """Only retry transient failures. Return just the newly ready deliveries."""
    msg = message(db, message_id)
    items = []
    for item in msg["deliveries"]:
        if item["state"] == "retryable":
            agent_id = item["agent_id"]
            db.execute("""UPDATE routing_deliveries SET state='ready',reason=NULL
                          WHERE message_id=? AND agent_id=?""", (message_id, agent_id))
            if check(db, msg["thread"], agent_id, message_id) is None:
                items.append(dict(item, state="ready", reason=None))
    return items


def mark_read(db, message_id, agent_id):
    return bool(db.execute("""UPDATE routing_deliveries SET is_read=1
                              WHERE message_id=? AND agent_id=? AND is_read=0
                                AND state NOT IN ('cancelled','undeliverable')""",
                           (message_id, agent_id)).rowcount)


def task_status(db, thread, task_id):
    """Routing status only. Host still owns run completion and any other gates."""
    rows = db.execute("""SELECT q.message_id,q.question_id,d.agent_id FROM routing_messages q
        JOIN routing_deliveries d USING(message_id)
        WHERE q.thread=? AND q.task_id=? AND q.kind='question'
        AND d.state NOT IN ('cancelled','undeliverable')
        AND NOT EXISTS (SELECT 1 FROM routing_messages a
                        WHERE a.kind='answer' AND a.reply_to=q.message_id)
        ORDER BY q.message_id""", (thread, task_id))
    waiting = [dict(row) for row in rows]
    state = "active"
    if waiting:
        state = "waiting_reply"
    elif db.execute("""SELECT 1 FROM routing_messages f
                       WHERE f.thread=? AND f.task_id=? AND f.kind='final'
                       AND NOT EXISTS (
                           SELECT 1 FROM routing_messages m JOIN routing_deliveries d USING(message_id)
                           WHERE m.thread=f.thread AND m.task_id=f.task_id
                             AND d.state NOT IN ('acked','delivered'))""",
                    (thread, task_id)).fetchone():
        state = "archived"
    return dict(state=state, waiting=waiting)


def claim(db, thread, agent_id, message_id):
    """Optional standalone consumer. Scheduler callers use check + their own
    run transitions instead. Only build model input after a successful claim.
    """
    if check(db, thread, agent_id, message_id) is not None:
        return None
    taken = db.execute("""UPDATE routing_deliveries SET state='running'
                          WHERE message_id=? AND agent_id=? AND state='ready'""",
                       (message_id, agent_id))
    if not taken.rowcount:
        return None
    info = _room(db, thread)
    msg = message(db, message_id)
    # Unclaimed, failed and revoked assignments must not leak via another claim.
    rows = db.execute("""SELECT m.message_id,m.sender,m.kind,m.question_id,m.reply_to,
                       CASE WHEN m.sender=? THEN m.text ELSE d.work END AS text
        FROM routing_messages m LEFT JOIN routing_deliveries d
          ON d.message_id=m.message_id AND d.agent_id=?
        WHERE m.thread=? AND m.task_id=? AND m.version IS ? AND m.message_id<=?
          AND (m.sender=? OR d.state IN ('running','acked','delivered'))
        ORDER BY m.message_id""",
        (agent_id, agent_id, thread, msg["task_id"], msg["version"], message_id, agent_id))
    return dict(thread=thread, agent_id=agent_id, message_id=message_id,
                task_id=msg["task_id"], version=msg["version"], root=info["root"],
                skills=info["project_skills"] + info["global_skills"],
                history=[dict(row) for row in rows])


def decide(db, message_id, agent_id, request_id, decision):
    """Route a decision from a running delivery. An answer must address that
    delivery's question. The host may catch RoutingError inside its transaction
    to retain the rejection audit.
    """
    msg = message(db, message_id)
    thread, task_id = msg["thread"], msg["task_id"]
    if not any(d["agent_id"] == agent_id and d["state"] == "running" for d in msg["deliveries"]):
        raise RoutingError("当前执行者没有运行中的投递")
    try:
        fields = {"to", "text", "kind", "sender", "reply_to", "question_id"}
        if not isinstance(decision, dict) or decision.keys() - fields:
            raise RoutingError("模型决策包含无效字段")
        if decision.get("kind") == "answer" and (
                msg["kind"] != "question" or decision.get("question_id") != msg["question_id"]):
            raise RoutingError("答复与当前执行的问题不匹配")
        targets = decision.get("to")
        if isinstance(targets, dict) and set(targets) == {"id"}:
            targets = [targets]
        return send(db, thread, request_id, decision.get("text"), targets,
                    actor=agent_id, task_id=task_id, version=msg["version"],
                    kind=decision.get("kind", "task"), claimed_sender=decision.get("sender"),
                    reply_to=decision.get("reply_to"), question_id=decision.get("question_id"))
    except RoutingError as exc:
        db.execute("INSERT INTO routing_errors VALUES (?,?,?,?,?)",
                   (thread, task_id, request_id, agent_id, str(exc)))
        raise


def errors(db, thread, task_id):
    return [dict(row) for row in db.execute("""SELECT * FROM routing_errors
        WHERE thread=? AND task_id=? ORDER BY rowid""", (thread, task_id))]
