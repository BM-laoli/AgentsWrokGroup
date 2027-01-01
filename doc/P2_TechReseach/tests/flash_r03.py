"""R03 live engineering checks. Gates delay real tool calls without changing them."""
from threading import Event
from unittest.mock import patch

import demo
from orbit import engineering
from orbit.engineering import revision
from orbit.locks import dispatch, manager
from orbit.project import locked_file
from orbit.run_limits import Limits
from orbit.scheduler import _executing
from tests.flash_audit import FlashAgent, FlashCase


class Editor(FlashAgent):
    def tools(self, observations):
        if not observations or "重读" in observations[-1].get("error", ""):
            return ["read_file"]
        if observations[-1]["name"] == "read_file":
            return ["edit_file"]
        return []


class PetMember(Editor):
    def tools(self, observations):
        task = _executing.get()["task_id"]
        if task == "R1":
            return []
        if task == "R3":
            return [] if observations else ["read_file"]
        return super().tools(observations)


class EngineeringFlashTests(FlashCase):
    def open_project(self, slots, *, nova=False, member=Editor):
        instruction = ("只办最后一条任务，宿主已将默认文件映射到指定文件。"
                       "修改任务先用 read_file，读到后用 edit_file 做唯一的最小替换，保留格式和换行。"
                       "若提示重读，立即用 read_file 重读并按最新内容重新编辑。"
                       "成功后直接简短答复林一，不转交。")
        members = {k: member("Byte", "开发", instruction=instruction)
                   for k in (("Byte", "Nova") if nova else ("Byte",))}
        self.start(members, {"Byte": slots}, manual=True, limits=Limits(retries=0))
        if nova:
            self.bind()

    def submit(self, key, path, text, budget=3, agent="Byte"):
        self.q.submit(key, "group", agent, f"{key} {text}", root=path.parent,
                      filename=path.name, budget=budget)

    def pause(self, key, tool=None):
        # At invoke the decision already exists, at _edit the write lease is held.
        module, name = (demo, "invoke") if tool else (engineering, "_edit")
        original = getattr(module, name)
        entered, release = Event(), Event()

        def gated(*args, **kwargs):
            if _executing.get()["task_id"] == key and (not tool or args[0]["name"] == tool):
                entered.set()
                if not release.wait(360):
                    raise TimeoutError(f"{key} 工具等待放行超时")
            return original(*args, **kwargs)

        self.enterContext(patch.object(module, name, gated))
        self.addCleanup(release.set)
        return entered, release

    def reached(self, key, signal):
        self.t.wait(lambda: signal.is_set() or self.t.state(key) not in ("running", "queued", "waiting_lock"),
                    f"{key} 工具检查点", 300)
        self.assertTrue(signal.is_set(), self.errors())

    def run_id(self, key):
        return self.t.rows("SELECT id FROM runs WHERE task_id=?", key)[0][0]

    def blocked(self, key, owner, mode):
        self.t.until_waiting(key)
        self.assertTrue(manager.blocking_paths(self.run_id(key), self.run_id(owner)))
        self.assertEqual([e["state"] for e in self.t.events()
                          if e["task_id"] == key and "state" in e], ["waiting_" + mode])

    def requests(self, key):
        return [c for c in self.calls if c["history"][-1]["text"].split()[1] == key]

    def finished(self, key, budget):
        calls = self.requests(key)
        self.assertEqual(self.t.state(key), "done", self.errors())
        self.assertEqual((len(calls), self.t.remaining(key)), (budget, 0))
        obs = calls[-1]["observations"]
        self.assertEqual([c["observations"] for c in calls], [obs[:i] for i in range(budget)])
        return obs

    def test_que_014_reversed_settings_reads(self):
        paths = [self.root / project / "settings.json" for project in ("P1", "P2")]
        sources = [b'{"id": "A-731", "keep": true}\r\n', b'{"id": "B-864", "keep": true}\r\n']
        for path, raw in zip(paths, sources):
            path.parent.mkdir()
            path.write_bytes(raw)
        self.open_project(2)
        started, release = self.pause("A", "read_file")
        task = "读取 settings.json，只在 id 字符串末尾追加 -ok，写入后回复。"
        self.submit("A", paths[0], task)
        self.q.start()
        self.reached("A", started)
        self.submit("B", paths[1], task)
        self.t.wait(lambda: len(self.requests("B")) >= 2 or self.t.state("B") == "failed",
                    "B 的读取结果进入模型")
        self.assertEqual(len(self.requests("A")), 1)
        release.set()
        self.t.drain()
        ids = set()
        for i, key in enumerate(("A", "B")):
            path, raw = paths[i], sources[i]
            expected = raw.replace(b'",', b'-ok",')
            read, edit = self.finished(key, 3)
            self.assertEqual(path.read_bytes(), expected)
            self.assertEqual((read["content"], read["revision"]), (raw.decode(), revision(raw)))
            self.assertEqual((edit["previous"], edit["revision"]), (revision(raw), revision(expected)))
            calls = self.requests(key)
            self.assertTrue(all(path.parent.name in c["system"] for c in calls))
            for foreign in (paths[1-i].parent.name, ("B-864", "A-731")[i], revision(sources[1-i])):
                self.assertNotIn(foreign, str(calls))
            pair = [read["call_id"], edit["call_id"]]
            for kind in ("decision", "engineering"):
                self.assertEqual([e["call_id"] for e in self.t.events() if e["task_id"] == key
                                  and e["type"] == kind and "call_id" in e], pair)
            ids.update(pair)
        self.assertEqual(len(ids), 4)

    def test_lck_001_stale_writer_must_reread(self):
        path = self.root / "timer.py"
        v1, v2, v3 = b"x = 1\ny = 0\n", b"x = 2\ny = 0\n", b"x = 2\ny = 2\n"
        path.write_bytes(v1)
        self.open_project(1, nova=True)
        ready, register = self.pause("R2", "edit_file")
        held, release = self.pause("R1")
        self.submit("R2", path, "读取 timer.py，只把 y 的数字改为最新读取的 x 的数字常量。"
                    "如版本冲突必须重读，重新取最新的 x 值修改 y。", 5, "Nova")
        self.q.start()
        self.reached("R2", ready)
        self.submit("R1", path, "读取 timer.py，只把 x = 1 改为 x = 2。")
        self.reached("R1", held)
        register.set()
        self.blocked("R2", "R1", "write")
        rereading, proceed = self.pause("R2", "read_file")
        release.set()
        self.reached("R2", rereading)
        self.assertIn("重读", self.requests("R2")[2]["observations"][-1]["error"])
        self.assertEqual(path.read_bytes(), v2)
        proceed.set()
        self.t.drain()
        first, written = self.finished("R1", 3)
        old, rejected, fresh, updated = self.finished("R2", 5)
        self.assertEqual([o["name"] for o in (old, rejected, fresh, updated)],
                         ["read_file", "edit_file"] * 2)
        self.assertEqual(first["revision"], old["revision"])
        self.assertEqual((old["revision"], written["previous"]), (revision(v1), revision(v1)))
        self.assertEqual((fresh["content"], fresh["revision"]), (v2.decode(), revision(v2)))
        self.assertEqual((written["revision"], updated["previous"]), (revision(v2), revision(v2)))
        self.assertEqual((updated["revision"], path.read_bytes()), (revision(v3), v3))

    def test_lck_002_byte_writer_before_reader(self):
        path = self.root / "pet.py"
        path.write_bytes(b"v = 1\n")
        self.open_project(3, member=PetMember)
        self.submit("R1", path, "只向林一确认收到 pet.py 维护通知，无需读写文件。", 1)
        owner = self.q.claim("Byte")
        ready, register = self.pause("R2", "edit_file")
        held, release = self.pause("R2")
        self.submit("R2", path, "读取 pet.py，只把 v = 1 改为 v = 2。")
        self.q.start()
        self.reached("R2", ready)
        # R1 holds a real host lease through its single confirmation, without a mutation.
        with dispatch(owner["id"], None, group="group", task="R1"), \
                locked_file(self.root, path.name, write=True, timeout=15):
            register.set()
            self.blocked("R2", "R1", "write")
            self.submit("R3", path, "只用 read_file 读取一次 pet.py，直接告诉林一 v 的值。", 2)
            self.blocked("R3", "R1", "read")
            self.assertFalse(held.is_set())
            self.q.execute(owner)
            self.assertEqual(self.finished("R1", 1), [])
        self.reached("R2", held)
        self.blocked("R3", "R2", "read")
        self.assertEqual(path.read_bytes(), b"v = 1\n")
        release.set()
        self.t.drain()
        before, written = self.finished("R2", 3)
        read, = self.finished("R3", 2)
        self.assertEqual(before["revision"], written["previous"])
        self.assertEqual(read["revision"], written["revision"])
        self.assertEqual((read["content"], path.read_bytes()), ("v = 2\n", b"v = 2\n"))

    def test_lck_008_independent_writes(self):
        paths = [self.root / name for name in ("server.py", "timer.py", "pet.py")]
        self.open_project(3)
        held, release = self.pause("R1")
        for i, path in enumerate(paths, 1):
            path.write_bytes(b"v = 0\n")
            self.submit(f"R{i}", path, f"读取 {path.name}，只把 v = 0 改为 v = {i}。")
            if i == 1:
                self.q.start()
                self.reached("R1", held)
        self.t.wait(lambda: all(self.t.state(k) not in ("queued", "running") for k in ("R2", "R3")),
                    "另外两个文件独立提交", 300)
        for i in (2, 3):
            self.finished(f"R{i}", 3)
            self.assertEqual(paths[i-1].read_bytes(), f"v = {i}\n".encode())
        self.assertEqual(paths[0].read_bytes(), b"v = 0\n")
        probe = manager.request("probe", [paths[0]], write=False, timeout=15)
        try:
            self.assertTrue(manager.blocking_paths("probe", self.run_id("R1")))
        finally:
            probe.cancel()
            release.set()
        self.t.drain()
        self.finished("R1", 3)
        self.assertEqual(paths[0].read_bytes(), b"v = 1\n")
