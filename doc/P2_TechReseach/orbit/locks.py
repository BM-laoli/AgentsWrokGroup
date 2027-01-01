"""Process-local file locks. Readiness reserves FIFO order, never a lease."""
from collections import defaultdict, deque
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import logging
import math
import os
from threading import current_thread, Event, Lock, Timer
from time import monotonic
from uuid import uuid4


def keys(paths):
    return tuple(sorted({os.path.normcase(os.path.abspath(p)) for p in paths}))


@dataclass(frozen=True)
class Lease:
    run_id: str
    paths: tuple
    write: bool
    generations: tuple


class Ticket:
    def __init__(self, manager, run_id, paths, write, request_id, deadline, ttl, group, task, priority):
        self.manager, self.run_id, self.paths = manager, run_id, paths
        self.write, self.request_id = write, request_id
        self.deadline, self.ttl = deadline, ttl
        self.group, self.task = group, task
        self.priority = priority  # Audit only. Task priority never changes lock order.
        self.signal = Event()
        self.state = "waiting"
        self.callback = self.lease = self.expires = None
        self.notified = self.committing = False

    def arm(self, callback):
        with self.manager._change():
            if self.state in ("waiting", "ready", "timeout") and not self.notified and self.callback is None:
                self.callback = callback
                if self.state == "timeout":
                    self.manager._notify(self)

    def cancel(self):
        with self.manager._change():
            if self.state not in ("waiting", "ready"):
                return False
            self.manager._finish(self, "cancelled")
            return True

    def wait(self):
        self.signal.wait()
        return self.manager.claim(self)


class LockManager:
    """One registration per set, ordered only against conflicting registrations.

    With an injected clock, call tick() after advancing it. Production deadlines
    use a single timer, including when no worker is blocked inside wait().
    """
    def __init__(self, clock=monotonic):
        self.clock = clock
        self._mutex = Lock()
        self._requests = {}
        self._generations = defaultdict(int)
        self._timer = self._alarm = None
        self._callbacks = []
        self.history = deque(maxlen=1024)

    def _record(self, t, state):
        self.history.append(dict(run_id=t.run_id, group=t.group, task=t.task, paths=t.paths,
                                 write=t.write, request_id=t.request_id, state=state, priority=t.priority,
                                 generations=t.lease.generations if t.lease else ()))

    def failed(self, lease, exc):
        with self._change():
            self.history.append(dict(run_id=lease.run_id, paths=lease.paths, state="failed",
                                     generations=lease.generations, reason=str(exc)))

    def _finish(self, t, state):
        del self._requests[t.request_id]
        t.state = state
        if state == "timeout":
            self._notify(t)
        t.callback = None
        t.signal.set()
        self._record(t, state)

    def _expire(self):
        now = self.clock()
        for t in list(self._requests.values()):
            if t.committing:
                continue
            if t.state == "held":
                if t.expires is not None and now >= t.expires:
                    self._finish(t, "expired")
            elif t.deadline is not None and now >= t.deadline:
                self._finish(t, "timeout")

    @staticmethod
    def _blockers(t, earlier):
        paths = set(t.paths)
        return {other.run_id for other in earlier
                if (other.write or t.write) and not paths.isdisjoint(other.paths)}

    def _notify(self, t):
        if t.callback is not None:
            self._callbacks.append(t.callback)
            t.callback, t.notified = None, True

    def _schedule(self):
        occupied, writers, deadlines = set(), set(), []
        for t in self._requests.values():
            blocked = occupied if t.write else writers
            if t.state == "waiting" and blocked.isdisjoint(t.paths):
                t.state = "ready"
                t.signal.set()
            if t.state == "ready":
                self._notify(t)
            due = t.expires if t.state == "held" else t.deadline
            if due is not None and not t.committing:
                deadlines.append(due)
            occupied.update(t.paths)
            if t.write:
                writers.update(t.paths)
        alarm = min(deadlines, default=None)
        # A platform timer can wake just before the monotonic deadline.
        if self.clock is monotonic and (alarm != self._alarm or self._timer is current_thread()):
            if self._timer:
                self._timer.cancel()
            self._alarm = alarm
            self._timer = None
            if alarm is not None:
                self._timer = Timer(max(0, alarm - self.clock()), self.tick)
                self._timer.daemon = True
                self._timer.start()
        callbacks, self._callbacks = self._callbacks, []
        return callbacks

    @contextmanager
    def _change(self):
        callbacks = []
        try:
            with self._mutex:
                self._expire()
                try:
                    yield
                finally:
                    callbacks = self._schedule()
        finally:
            for callback in callbacks:
                try:
                    callback()
                except Exception:
                    logging.exception("文件锁就绪回调失败")

    def tick(self):
        with self._change():
            pass

    def blocking_paths(self, waiter, holder):
        """Snapshot only conflicts between these two run IDs, never revoke a lease."""
        with self._mutex:
            return sorted({p for w in self._requests.values()
                           if w.run_id == waiter and w.state == "waiting"
                           for h in self._requests.values()
                           if h.run_id == holder and h.state == "held" and (h.write or w.write)
                           for p in w.paths if p in h.paths})

    def request(self, run_id, paths, *, write=True, request_id=None, timeout=None,
                ttl=None, group=None, task=None, priority=0):
        paths = keys(paths)
        if not paths or any(not math.isfinite(x) or x <= 0 for x in (ttl, timeout) if x is not None):
            raise ValueError("文件集合或时限无效")
        request_id = request_id if request_id is not None else uuid4().hex
        with self._change():
            existing = self._requests.get(request_id)
            if existing:
                if (existing.run_id, existing.paths, existing.write) != (run_id, paths, write):
                    raise ValueError("申请编号已被其他请求占用")
                return existing
            deadline = None if timeout is None else self.clock() + timeout
            t = Ticket(self, run_id, paths, write, request_id, deadline, ttl, group, task, priority)
            if any(other.run_id == run_id for other in self._requests.values()):
                self._check_cycle(t)
            self._requests[request_id] = t
            return t

    def _check_cycle(self, t):
        # Include queue dependencies (a writer ahead of a reader) in addition
        # to holders. Reject the new edge, leaving existing grants intact.
        earlier, graph = [], defaultdict(set)
        for other in self._requests.values():
            if other.state == "waiting":
                graph[other.run_id].update(self._blockers(other, earlier))
            earlier.append(other)
        todo = self._blockers(t, earlier)
        visited = set()
        while todo:
            owner = todo.pop()
            if owner == t.run_id:
                self._record(t, "deadlock")
                raise ValueError(f"{t.run_id} {t.paths} 锁循环等待或升级冲突")
            visited.add(owner)
            todo.update(graph[owner] - visited)

    def claim(self, t, *, once=False):
        with self._change():
            if t.state == "timeout":
                raise TimeoutError(f"{t.run_id} {t.paths} 锁等待超时")
            if self._requests.get(t.request_id) is not t or t.state not in ("ready", "held"):
                raise ValueError(f"锁申请无效或未就绪 {t.state}")
            if once and t.state == "held":
                raise ValueError("锁申请已被领取")
            if t.state == "ready":
                for p in t.paths:
                    self._generations[p] += 1
                t.lease = Lease(t.run_id, t.paths, t.write,
                                tuple(self._generations[p] for p in t.paths))
                t.state = "held"
                if t.ttl is not None:
                    t.expires = self.clock() + t.ttl
                self._record(t, "granted")
            return t.lease

    def _owner(self, lease, run_id):
        return next((t for t in self._requests.values()
                     if t.lease is lease and t.run_id == run_id and t.state == "held"), None)

    def release(self, lease, run_id):
        with self._change():
            t = self._owner(lease, run_id)
            if not t or t.committing:
                return False
            self._finish(t, "released")
            return True

    def renew(self, lease, run_id):
        with self._change():
            t = self._owner(lease, run_id)
            if not t or t.ttl is None:
                return False
            t.expires = self.clock() + t.ttl
            return True

    @contextmanager
    def fence(self, lease, run_id, paths):
        """Pin a live generation only for the final filesystem mutation."""
        with self._change():
            t = self._owner(lease, run_id)
            if not t or not t.write or t.committing or not set(keys(paths)) <= set(t.paths):
                raise ValueError(f"{run_id} 写入凭证失效或无写权限")
            t.committing = True
        try:
            yield
        finally:
            with self._change():
                t.committing = False
                self._expire()


manager = LockManager()
_environment = ContextVar("file_dispatch", default=None)


@contextmanager
def dispatch(run_id, suspend, ticket=None, *, group=None, task=None):
    token = _environment.set((run_id, suspend, ticket, group, task))
    try:
        yield
    finally:
        _environment.reset(token)


@contextmanager
def hold(paths, *, write=True, on_wait=None, timeout=None, ttl=None, group=None, task=None):
    run_id, suspend, ticket, thread, task_id = _environment.get() or (uuid4().hex, None, None, None, None)
    group = thread if group is None else group
    task = task_id if task is None else task
    if ticket is not None:
        if (ticket.manager, ticket.run_id, ticket.paths, ticket.write) != (manager, run_id, keys(paths), write):
            raise ValueError("恢复请求与原锁申请不匹配")
        _environment.set((run_id, suspend, None, thread, task_id))
    else:
        ticket = manager.request(run_id, paths, write=write, timeout=timeout,
                                 ttl=ttl, group=group, task=task)
    if ticket.state == "waiting":
        try:
            if on_wait:
                on_wait()
        except BaseException:
            ticket.cancel()
            raise
        if suspend is not None:
            # The scheduler unwinds the tool stack here and owns this reservation.
            suspend(ticket)
            ticket.cancel()
            raise RuntimeError("suspend 必须中断工具调用")
    try:
        ticket.signal.wait()
        lease = manager.claim(ticket, once=True)
    except BaseException:
        ticket.cancel()
        raise
    try:
        yield lease
    finally:
        manager.release(lease, run_id)
