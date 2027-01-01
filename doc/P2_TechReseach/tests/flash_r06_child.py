"""An isolated, metered scheduler that exits while R2 is waiting to edit timer.py."""
import json
import os
from pathlib import Path
import sys
import threading
from time import monotonic, sleep
from unittest.mock import patch

import demo
from orbit import engineering
from orbit.locks import manager
from orbit.project import current_lease
from orbit.run_limits import Limits
from orbit.scheduler import Scheduler
from orbit.store import Store
from tests import flash_audit
from tests.flash_r06 import CAPS, CHILD_CAPS, ORIGINAL, TIMER, submit_edit, task, writer
from tests.live import PROFILE, Trial


def main(case, db):
    flash_audit.CAPS.update(CAPS)
    meter = flash_audit.Meter(case)
    meter.limit = CHILD_CAPS[case]
    # Fresh interpreter. Only the scheduler workers make Pi calls.
    flash_audit._active = meter
    sys.addaudithook(flash_audit._before_spawn)
    threading.setprofile(meter.observe)
    root = db.parent
    ready, held = threading.Event(), threading.Event()
    ttl = 5
    evidence = {}

    def stop(code):
        with meter.lock:
            report = dict(case=case, started=len(meter.calls), limit=meter.limit, valid=meter.success,
                          running=meter.running, blocked=meter.blocked, peak=meter.peak,
                          tasks=sorted(task(c) for c in meter.calls), **evidence)
            print("R06_CHILD " + json.dumps(report), flush=True)
            os._exit(code)

    def order(request):
        obs = request["observations"]
        if len(obs) != 1:
            return
        if obs[0].get("content") != ORIGINAL.decode():
            stop(43)
        if task(request) == "R2":
            ready.set()
            if not held.wait(550):
                stop(44)
        elif not ready.wait(550):
            stop(45)

    q = Scheduler(Store(db, profile_path=PROFILE), {"Byte": 2}, members={"Byte": writer(order)},
                  limits=Limits(retries=0))
    trial = Trial(q, root)
    invoke, edit, replace = demo.invoke, engineering._edit, os.replace

    def timed(action, *args, **kwargs):
        return invoke(action, *args, ttl=ttl if action["name"] == "edit_file" else None, **kwargs)

    def inside_lock(path, *args):
        lease = current_lease()
        if lease.run_id != ids["R1"] or path != root / TIMER or not lease.write:
            stop(46)
        # Upper bound on the expiry of the actual finite lease, in the same
        # system monotonic clock the parent uses to delay recovery.
        evidence.update(owner=lease.run_id, waiter=ids["R2"], expires=monotonic() + ttl)
        held.set()
        trial.wait(lambda: trial.state("R2") == "waiting_lock", "R2 等待写锁", ttl - 1)
        if not manager.blocking_paths(ids["R2"], lease.run_id):
            stop(47)
        if case == "LCK-027":
            stop(42)
        return edit(path, *args)

    def after_replace(src, dst):
        replace(src, dst)
        if dst == root / TIMER and case == "LCK-028":
            stop(42)

    for key in ("R1", "R2"):
        submit_edit(q, root, key, 5)
    ids = dict(trial.rows("SELECT task_id,id FROM runs"))
    with patch.object(demo, "invoke", timed), patch.object(engineering, "_edit", inside_lock), \
            patch.object(os, "replace", after_replace):
        q.start()
        deadline = monotonic() + 620
        while monotonic() < deadline:
            if trial.rows("SELECT id FROM runs WHERE state NOT IN ('queued','running','waiting_lock')"):
                stop(48)
            sleep(.1)
        stop(49)


if __name__ == "__main__":
    main(sys.argv[1], Path(sys.argv[2]))
