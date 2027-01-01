"""Model call limits. All writes participate in the scheduler's transaction."""
import json
import hmac
from pathlib import Path
from threading import Lock, TIMEOUT_MAX

from .agent import ModelError
from .store import _unprotect, saved_profile


class CoolingDown(ModelError):
    """A peer was rate-limited after this slot was claimed."""
    def __init__(self, until):
        self.until = until
        super().__init__("模型供应商限流，已执行的写入请先核对。")


class TransientError(ModelError):
    def __init__(self, status, retry_after=0):
        self.status = status
        # Check bounds before converting untrusted JSON integers to SQLite REAL.
        self.delay = (retry_after if type(retry_after) in (int, float)
                      and 0 < retry_after <= TIMEOUT_MAX else 0)
        super().__init__("模型供应商限流。" if status == 429 else
                         "模型请求超时。" if status in (408, 504) else "模型服务暂时不可用。")


def prepare(db):
    for statement in (
        """CREATE TABLE IF NOT EXISTS plan_budget(
             plan_id TEXT PRIMARY KEY, remaining INTEGER NOT NULL CHECK(remaining >= 0))""",
        """CREATE TABLE IF NOT EXISTS model_failures(
             run_id TEXT PRIMARY KEY, attempts INTEGER NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS model_cooldown(
             profile TEXT PRIMARY KEY, deadline REAL NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS transfers(
             task_id TEXT, sender TEXT, recipient TEXT, body TEXT, progress TEXT, count INTEGER,
             PRIMARY KEY(task_id,sender,recipient,body,progress))""",
    ):
        db.execute(statement)


def share(db, key, budget):
    if type(budget) is not int or not 1 <= budget <= 2**63-1:
        raise ValueError("分支共享预算必须为正整数。")
    db.execute("INSERT INTO plan_budget VALUES(?,?)", (key, budget))


def debit(db, key):
    # Called before a real model call, inside the same transaction as the
    # ordinary task debit. Losing either race rolls back both debits.
    row = db.execute("""SELECT b.plan_id FROM plan_budget b JOIN plan_jobs j
                        ON j.plan_id=b.plan_id WHERE j.task_id=?""", (key,)).fetchone()
    if row and not db.execute("""UPDATE plan_budget SET remaining=remaining-1
                                WHERE plan_id=? AND remaining>0""", (row[0],)).rowcount:
        raise ModelError("分支共享的模型调用预算已耗尽。")


def _progress(db, key):
    # Re-reading an unchanged version or rerunning an identical check does not
    # earn another round of identical handoffs.
    changes = {}
    for (raw,) in db.execute("""SELECT payload FROM events WHERE task_id=? AND
            json_extract(payload,'$.type') IN ('engineering','file','mcp') ORDER BY seq""", (key,)):
        event = json.loads(raw)
        if event.get("state") or event.get("error") or event.get("complete") is False:
            continue
        path = event.get("path", "")
        if event["type"] == "engineering" and event.get("revision"):
            changes[path] = event["revision"]
            if "exit_code" in event:
                changes["test/" + path] = (event["revision"], event["exit_code"])
        elif event["type"] == "file":
            changes[path] = event.get("revision", "created")
        elif event["type"] == "mcp":
            changes["mcp/" + event["name"]] = (
                event.get("slept"), event.get("elapsed"), event.get("driftSeconds"), event.get("recorded"))
    return json.dumps(changes, sort_keys=True)


class Limits:
    """Optional per-identity profiles are paths to trusted, read-only Orbit databases."""
    def __init__(self, *, profiles=None, retries=2, detect_loops=True):
        if type(retries) is not int or not 0 <= retries <= 10:
            raise ValueError("重试次数须为 0 到 10 的整数。")
        self.retries = retries
        self.detect_loops = detect_loops
        self._sources = {name: Path(path).resolve() for name, path in (profiles or {}).items()}
        self._profiles = {path: saved_profile(path) for path in set(self._sources.values())}
        self._scopes = {}
        self._until = {}
        self._lock = Lock()

    def credentials(self, store, name):
        if name not in self._sources:
            return store.credentials()
        url, model, blob = self._profiles[self._sources[name]]
        key = _unprotect(blob, url)
        if not key:
            raise ModelError("该成员的模型配置已失效。")
        return dict(base_url=url, model=model, api_key=key)

    def bind(self, store):
        # Different profile files may contain the same provider credential.
        # Store neither the key nor the profile path in the cooldown table.
        self._scopes.clear()
        self._until.clear()
        profiles = {**self._profiles, None: getattr(store, "_profile", None)}
        for source, profile in profiles.items():
            if profile:
                url, _, blob = profile
                key = _unprotect(blob, url)
            elif self._profiles and source is None:
                # A writable default store can share a credential with a
                # read-only member profile, even when their model names differ.
                try:
                    default = store.credentials()
                except ValueError:
                    continue
                url, key = default.get("base_url"), default.get("api_key")
            else:
                continue
            if key and url:
                self._scopes[source] = hmac.digest(key.encode(), url.rstrip("/").encode(), "sha256").hex()

    def _scope(self, name):
        return self._scopes.get(self._sources.get(name), "default")

    def available(self, db, name, now):
        scope = self._scope(name)
        row = db.execute("SELECT deadline FROM model_cooldown WHERE profile=?", (scope,)).fetchone()
        with self._lock:
            if row and row[0] > now:
                self._until[scope] = row[0]
                return False
            self._until.pop(scope, None)
            return True

    def deadline(self, name):
        with self._lock:
            return self._until.get(self._scope(name))

    def retry(self, db, job, exc, now):
        count = db.execute("""INSERT INTO model_failures VALUES(?,1) ON CONFLICT(run_id)
            DO UPDATE SET attempts=attempts+1 RETURNING attempts""", (job["id"],)).fetchone()[0]
        delay = max(exc.delay, 2**(count - 1))
        if exc.status == 429:
            scope = self._scope(job["agent"])
            deadline = db.execute("""INSERT INTO model_cooldown VALUES(?,?) ON CONFLICT(profile)
                DO UPDATE SET deadline=MAX(deadline,excluded.deadline) RETURNING deadline""",
                                  (scope, now + delay)).fetchone()[0]
            with self._lock:
                self._until[scope] = deadline
        return f"{exc}共尝试 {count} 次。", delay if count <= self.retries else None

    def loop(self, db, job, to, body):
        if not self.detect_loops:
            return False
        key = job["task_id"]
        count = db.execute("""INSERT INTO transfers VALUES(?,?,?,?,?,1)
            ON CONFLICT(task_id,sender,recipient,body,progress)
            DO UPDATE SET count=count+1 RETURNING count""",
            (key, job["agent"], to, body.strip(), _progress(db, key))).fetchone()[0]
        return count >= 3

    @staticmethod
    def loop_message(job, to):
        return f"{job['agent']} → {to} 第三次重复交接，最近两次交接间没有新版本或新工具结果，已停止。"
