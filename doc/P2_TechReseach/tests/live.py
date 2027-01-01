"""Opt-in live checks. Invoke with python -m tests.live --live [case ...].

Uses the real saved provider via PythonAgent -> Node -> Pi. No network stubs,
model patches, copied project code, production session events or saved replies.
"""
import argparse
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from http.client import HTTPConnection
from threading import Thread
from uuid import uuid4

import demo
import webapp
from orbit import dag, routing
from orbit.agent import BRIDGE
from orbit.engineering import FILE, revision
from orbit.locks import manager
from orbit.project import locked_file
from orbit.room import snapshot
from orbit.scheduler import Scheduler
from orbit.store import Store

DATA = Path(__file__).resolve().parents[1] / ".data"
MAIN_PROFILE = DATA / "orbit.sqlite3"
PROFILE = DATA / "profiles" / "deepseek.sqlite3"


def _meter_launches(tag):
    """Count Pi launches across crash children. Never persist prompts or credentials."""
    if not tag.isascii() or not tag.replace("-", "").isalnum() or len(tag) > 80:
        raise ValueError("无效的实测计数标签")
    folder = DATA / "live-counts" / tag
    folder.mkdir(parents=True, exist_ok=True)

    def record(event, args):
        if event != "subprocess.Popen" or str(BRIDGE) not in args[1]:
            return
        env = args[3] or {}
        flash = (env.get("ORBIT_MODEL") == "deepseek-flash" and
                 env.get("ORBIT_API_BASE", "").rstrip("/") == "https://api.deepseek.com")
        # A separate append-only file per process survives abrupt os._exit().
        with (folder / f"{os.getpid()}.bin").open("ab", buffering=0) as out:
            out.write(b"F" if flash else b"O")

    sys.addaudithook(record)


if os.environ.get("ORBIT_LIVE") == "1" and os.environ.get("ORBIT_LIVE_METER"):
    _meter_launches(os.environ["ORBIT_LIVE_METER"])


SOURCE = """class Potato:
    def extend(self):
        if self.state == '待机':
            return
        self.remaining += 300
        if self.deadline is not None:
            self.deadline += 300
    def contextMenuEvent(self):
        self.extend()
"""


ATLAS_PROMPT = ("请你现在同时派发两个独立任务给 Byte 和 Pico。"
                    "Byte 提供一句话的倒计时设计建议，不改代码；Pico 用测量工具检查休眠 60 秒只扣 18 秒的误差。"
                    "两人分别提交后由你汇总两份结果，直接回复林一。请实际派单，不要只给计划。")


def require(condition, reason):
    if not condition:
        raise AssertionError(reason)


@dataclass
class Trial:
    q: Scheduler
    root: Path
    thread: str = "group"

    def say(self, *parts):
        text = " ".join(str(p) for p in parts)
        profile = self.q.store.credentials()
        for value in (profile["api_key"], profile["base_url"]):
            text = text.replace(value, "[redacted]")
        print(text, flush=True)

    def rows(self, sql, *args):
        with closing(sqlite3.connect(self.q.store.path)) as db:
            return db.execute(sql, args).fetchall()

    def events(self, thread=None):
        return snapshot(self.q.store.path, thread or self.thread)[0]

    def wait(self, condition, label, timeout=180):
        end = monotonic() + timeout
        while not condition():
            if monotonic() >= end:
                raise AssertionError("超时 " + label)
            sleep(.08)

    def drain(self):
        self.wait(lambda: not self.q.active(), "仍有活跃任务", 360)

    def submit(self, key, agent, text, budget=6, thread=None):
        self.q.submit(key, thread or self.thread, agent, text, budget=budget, root=self.root)

    def state(self, key):
        return self.rows("SELECT state FROM runs WHERE task_id=? ORDER BY trigger_seq DESC LIMIT 1", key)[0][0]

    def remaining(self, key):
        return self.rows("SELECT remaining FROM tasks WHERE id=?", key)[0][0]

    def until_waiting(self, key):
        self.wait(lambda: self.state(key) not in ("queued", "running"), "等待文件锁")
        require(self.state(key) == "waiting_lock", "未进入 waiting_lock")

    def trace(self):
        for seq, raw in self.rows("SELECT seq,payload FROM events ORDER BY seq"):
            event = json.loads(raw)
            name = event.get("agent", "")
            kind = event["type"]
            if kind == "error" and event.get("message") == "已停止接力。":
                continue
            if kind == "message" and name != demo.USER:
                self.say(seq, name, event["text"][:240])
            elif kind in ("error", "engineering", "mcp", "file", "plan"):
                self.say(seq, name, kind, {k: event[k] for k in (
                    "name", "state", "message", "error", "exit_code", "revision", "path", "driftSeconds"
                ) if k in event})
        self.say("runs", dict(Counter(self.rows("SELECT agent,state FROM runs"))))

    def group_join(self):
        work = self.q.collaboration
        payload = dict(key=uuid4().hex, thread=self.thread, text="请汇总计时方案和实测误差，注明具体秒数。",
                       targets={"Byte": "只讲设计，不改代码。用两句话说明如何用截止时间避免倒计时漂移。",
                                "Pico": "请实际调用测量工具，检查桌宠休眠 60 秒、只扣时 18 秒的误差，报告秒数。"},
                       join="Atlas", root=self.root)
        first = work.dispatch(**payload)
        again = work.dispatch(**payload)
        require(first == again, "重放回执变化")
        self.drain()
        report = work.describe(first["plan_id"])
        events = self.events()
        require(len(first["jobs"]) == 2 and len(report["jobs"]) == 3, "派单或汇合数量异常")
        require(report["graph"]["state"] == "done", "分支未汇合")
        require(sum(e["type"] == "message" and e["agent"] == demo.USER for e in events) == 1, "原始消息重复")
        require([e["driftSeconds"] for e in events if e["type"] == "mcp"] == [42], "缺少唯一的 42 秒 MCP 回执")
        join = [e for e in events if e["type"] == "assignment" and e["node_id"] == "Atlas"]
        require(len(join) == 1 and set(join[0]["sources"]) == {"Byte", "Pico"}, "汇总缺输入或重复启动")
        nodes = {n["node_id"]: n for n in report["graph"]["nodes"]}
        for user in ("Byte", "Pico"):
            require(nodes[user]["result"] == nodes["Atlas"]["inputs"][user], "前置结果错配")
        require("42" in str(nodes["Atlas"]["result"]) and "截止" in str(nodes["Atlas"]["result"]), "最终回复漏掉方案或实测值")
        with self.q.tx() as db:
            require(routing.message(db, first["message_id"])["all_delivered"], "未确认全部收件人")
        require(work.dispatch(**payload) == first and not self.q.active(), "完成后重放重复调度")

    def lock_wait(self):
        path = self.root / FILE
        path.write_text(SOURCE, encoding="utf8")
        with locked_file(self.root, FILE):
            self.submit("suite", "Pico", "请现在运行桌宠延长 5 分钟验收套件，确认实测结果后答复林一。", budget=5)
            self.until_waiting("suite")
            start = monotonic()
            require(self.remaining("suite") == 4, "第一次调用后的预算不符")
            self.submit("other", "Byte", "只回答计时单位是什么，简短回复林一，不用工具或转交。", budget=2)
            while monotonic() - start < 30:
                events, active = snapshot(self.q.store.path, self.thread)
                require(any(t["task_id"] == "suite" and t["state"] == "waiting_lock" for t in active), "等待状态丢失")
                require(self.remaining("suite") == 4, "等待时扣费")
                require(sum(e.get("state") == "waiting_read" for e in events) == 1, "重复登记读锁")
                sleep(.5)
            self.say("hold_seconds", round(monotonic()-start, 1), "remaining", self.remaining("suite"),
                     "other", self.state("other"))
            require(self.state("other") == "done", "单全局槽未及时补位")
        self.drain()
        receipts = [e for e in self.events() if e["type"] == "engineering"]
        require(len(receipts) == 2 and receipts[0]["call_id"] == receipts[1]["call_id"], "恢复调用不唯一")
        require(receipts[1].get("exit_code") == 0 and receipts[1]["revision"] == revision(path.read_bytes()), "未验证相同版本")
        require(self.remaining("suite") == 3 and self.state("suite") == "done", "恢复未正常结束")


    def competing_edits(self):
        path = self.root / FILE
        source = 'pause_label = "Pause"\nreset_label = "Reset"\n' + SOURCE
        path.write_text(source, encoding="utf8")
        targets = {"pause": ("Pause", "暂停"), "reset": ("Reset", "重置")}
        # Admit both real readers together, then keep one shared reader until
        # both model-generated edits have actually reached the writer queue.
        with locked_file(self.root, FILE):
            for key, (_, replacement) in targets.items():
                self.submit(key, "Byte", f"实际修改 tomato_potato.py，只把 {key}_label 的值改为中文“{replacement}”，保留其余内容。"
                            "如果版本变化，重读后合并。修改成功后请 Pico 运行延长 5 分钟套件做回归。", budget=9)
            for key in targets:
                self.until_waiting(key)
            gate = manager.request("live-reader", [path], write=False)
        require(gate.signal.wait(5), "共享读者未获准")
        lease = manager.claim(gate)
        try:
            def writing_or_finished(key):
                return ((self.state(key) == "waiting_lock" and
                         any(e.get("state") == "waiting_write" and e["task_id"] == key for e in self.events()))
                        or self.state(key) in ("done", "failed", "handed_off"))
            self.wait(lambda: all(writing_or_finished(k) for k in targets), "两名写者未登记")
            require(all(self.state(k) == "waiting_lock" for k in targets), "没有形成同版本写锁竞争")
            self.submit("other", "Byte", "请简短说明什么是单调时钟，不改文件，直接答复林一。", 2)
            self.wait(lambda: self.state("other") in ("done", "failed"), "独立工作未补位")
            require(self.state("other") == "done" and path.read_text(encoding="utf8") == source, "补位期间提前写入")
        finally:
            manager.release(lease, "live-reader")
        self.drain()
        events = self.events()
        tools = [e for e in events if e["type"] == "engineering"]
        changes = [e for e in tools if e["name"] == "edit_file" and "revision" in e]
        require(len(changes) == 2 and changes[0]["revision"] == changes[1]["previous"], "两个成功版本未串联")
        require(len([e for e in tools if "重读" in e.get("error", "")]) == 1, "没有观察到一次过期版本拒绝")
        expected = source.replace("Pause", "暂停").replace("Reset", "重置")
        require(path.read_text(encoding="utf8") == expected, "任务覆盖了其他行或改动缺失")
        for key in targets:
            agents = self.rows("SELECT agent,state FROM runs WHERE task_id=? ORDER BY trigger_seq", key)
            # An older revision can legitimately cause another Byte/Pico exchange.
            require(agents[0] == ("Byte", "handed_off") and agents[1][0] == "Pico"
                    and agents[-1][1] == "done" and all(state == "handed_off" for _, state in agents[:-1]),
                    f"{key} 未完成直接交接")
            require(any(e["task_id"] == key and e.get("exit_code") == 0 for e in tools),
                    f"{key} 交接后未执行回归测试")
        require(any(e.get("exit_code") == 0 and e.get("revision") == revision(path.read_bytes())
                    for e in tools), "最终版本未通过套件")


    def atlas_request(self):
        self.submit("atlas", "Atlas", ATLAS_PROMPT, budget=7)
        self.drain()
        events = self.events()
        branches = [e for e in events if e["type"] == "assignment"]
        require(len({e.get("task_id") for e in branches}) >= 2, "Atlas 未创建两个独立分支")
        require(len(branches) == 3 and {e["node_id"] for e in branches[:2]} == {"Byte", "Pico"}
                and branches[-1]["node_id"] == "Atlas" and set(branches[-1]["sources"]) == {"Byte","Pico"},
                "Atlas 汇合缺失或重复")
        require(self.q.collaboration.describe("atlas")["graph"]["state"] == "done", "分工未完成")
        require(sum(e["type"] == "decision" for e in events) <= 7, "超出原任务预算")
        require(sum(e["type"] == "assignment" for e in self.q.stream("atlas")) == 3, "原请求回放漏掉分支")
        require(any(e["type"] == "mcp" and e.get("driftSeconds") == 42 for e in events), "缺少实测误差")
        require(any(e["type"] == "message" and e.get("agent") == "Atlas" and e["text"].startswith("@林一")
                    and "42" in e["text"] for e in events), "Atlas 未汇总两份结果")

    def scoped_identity(self):
        work = self.q.collaboration
        for number, token in [(1, "TEST-491"), (2, "PROD-702")]:
            project = self.root / f"P{number}"
            project.mkdir()
            (project / FILE).write_text(f'build = "{token}"\n', encoding="utf8")
            work.configure(f"G{number}", project, {f"B{number}": "Byte"})
        try:
            work.dispatch("invalid", "G1", "cross", [{"id": "B2"}], root=self.root / "P1")
        except routing.RoutingError:
            pass
        else:
            raise AssertionError("跨群 ID 被误投")
        for number in (1, 2):
            work.dispatch(f"leg{number}", f"G{number}",
                          "用 read_file 读取当前工程的 tomato_potato.py，只回复文件里 build 的真实取值，不要修改。",
                          ["@Byte"], root=self.root / f"P{number}")
        self.drain()
        require(self.rows("SELECT agent,state FROM runs ORDER BY trigger_seq") == [("B1","done"),("B2","done")],
                "同名身份误投或跨群产生额外任务")
        for number, token in [(1, "TEST-491"), (2, "PROD-702")]:
            results = work.describe(f"leg{number}")["graph"]["nodes"]
            source = (self.root / f"P{number}" / FILE).read_bytes()
            require(len(results) == 1 and token in results[0]["result"], "回复不包含该工程版本")
            require(any(e.get("name") == "read_file" and e.get("revision") == revision(source)
                        for e in self.events(f"G{number}")), "缺少本工程读取凭证")

    def queued_context(self):
        q = self.q
        q.set_online("Pico", False)
        self.submit("first", "Pico", "只复述这项验收的版本号、阈值和单号，直接回复林一。版本 v7，阈值 90 秒，单号 A-71。", 2)
        for i in range(50):
            self.submit(f"noise{i}", "Pico", "无关信息 B-99 " + "本条是排队取消样本。" * 35, 1)
        require(self.rows("SELECT count(*) FROM runs WHERE state='queued'") == [(51,)], "排队数量错误")
        for i in range(50):
            q.stop(f"noise{i}")
        q.set_online("Pico", True)
        self.drain()
        replies = [e["text"] for e in self.events() if e.get("agent") == "Pico" and e["type"] == "message"]
        require(len(replies) == 1 and all(k in replies[0] for k in ("v7", "90", "A-71"))
                and "B-99" not in replies[0], "触发消息被无关历史替代")
        require(self.rows("SELECT count(*) FROM runs WHERE state='stopped'") == [(50,)], "取消的任务被执行")


    def conditional_graph(self):
        work = self.q.collaboration
        rec = work.plan("PET", self.thread, "依据实际误差决定下一步", [
            dict(node_id="M", agent_id="Pico", prompt=(
                "实际调用 measure 检查休眠 75 秒、扣减 68 秒的误差。将结果直接回复林一，"
                "回复正文必须是一个 JSON 对象，包含数值字段 driftSeconds 和布尔字段 abnormal。"
                "误差大于 1 秒才算异常，不要代码块。"),
                requires={"abnormal": True}, maximum={"driftSeconds": 75})],
            auto_seal=False, root=self.root)
        self.drain()
        first = work.describe("PET")["graph"]["nodes"][0]
        require(first["state"] == "done", "实测结果未通过 JSON 交付校验")
        measures = [e.get("driftSeconds") for e in self.events() if e["type"] == "mcp"]
        require(measures == [7] and first["result"]["driftSeconds"] == measures[0], "实测与交付不符")
        def choose(data):
            if data["driftSeconds"] > 1:
                return [dict(node_id="F", agent_id="Byte",
                             prompt="基于前置数据提出一句修复建议，带上实测误差秒数，不改代码，直接回复林一。")]
            return [dict(node_id="OK", agent_id="Atlas", prompt="说明通过原因")]
        with work.change("PET") as db:
            dag.branch(db, rec["jobs"][0]["attempt_id"], "route", choose)
        self.drain()
        graph = work.describe("PET")["graph"]
        require([n["node_id"] for n in graph["nodes"]] == ["M","F"], "误选分支")
        fix = graph["nodes"][1]
        require(fix["inputs"] == {"M": first["result"]} and "7" in str(fix["result"]), "修复分支未消费实测值")
        with work.change("PET") as db:
            dag.seal(db, "PET")
        require(work.describe("PET")["graph"]["state"] == "done", "不能完成交付")

    def slots(self):
        q = self.q
        q.set_online("Byte", False)
        for n in range(5):
            self.submit(f"T{n}", "Byte", f"只回复本任务的编号 JOB-{n}，不调工具，不转发。", 2, f"G{n%2}")
        require(self.rows("SELECT COUNT(*) FROM runs WHERE state='queued'") == [(5,)], "未保留五项排队任务")
        q.set_online("Byte", True)
        peak = 0
        deadline = monotonic() + 120
        while q.active():
            states = self.rows("SELECT task_id,state FROM runs ORDER BY trigger_seq")
            busy = [k for k,s in states if s == "running"]
            peak = max(peak, len(busy))
            require(len(busy) <= 3 and len(states) == 5, "并发超过上限或错误交接")
            if "T3" in busy:
                require(any(s == "done" for _,s in states[:3]), "没有空位便启动第四项")
            require(monotonic() < deadline, "五项任务超时")
            sleep(.05)
        self.say("peak", peak)
        require(peak == 3, "未观察到三个槽同时占用")
        for n in range(5):
            key = f"T{n}"
            replies = [e["text"] for e in self.events(f"G{n%2}") if e["task_id"] == key
                       and e["type"] == "message" and e["agent"] == "Byte"]
            require(replies == [f"@林一 JOB-{n}"] and self.remaining(key) == 1, "任务结果或预算串线")


    def web_join(self):
        # No injection at the HTTP, scheduler, Pi or model boundaries.
        path = self.root / "web.sqlite3"
        with webapp.make_server(0, path, root=self.root, profile_path=PROFILE) as app:
            thread = Thread(target=app.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
            thread.start()
            try:
                def api(endpoint, payload=None):
                    with closing(HTTPConnection(*app.server_address, timeout=210)) as conn:
                        if payload is None:
                            conn.request("GET", "/api/" + endpoint)
                        else:
                            conn.request("POST", "/api/" + endpoint, json.dumps(payload),
                                         {"Content-Type": "application/json"})
                        with conn.getresponse() as response:
                            raw = response.read()
                            require(response.status == 200, f"HTTP {response.status}")
                            require(self.q.store.credentials()["api_key"].encode() not in raw, "响应中返回密钥")
                            if endpoint.startswith("watch/"):
                                return [json.loads(line) for line in raw.splitlines()]
                            return json.loads(raw)
                profile = api("status")["config"]
                require(profile.get("read_only") and profile.get("has_key"), "未开启只读模型配置")
                request = dict(at="Atlas", text=ATLAS_PROMPT, request_id=uuid4().hex, thread="")
                ack = api("submit", request)
                events = api("watch/" + ack["thread"])
                require(events[-1]["type"] == "done", "未正常关闭订阅")
                require(api("submit", request) == ack and not app.scheduler.active(), "重放重复执行")
                assignments = [e["node_id"] for e in events if e["type"] == "assignment"]
                self.say("web steps", assignments)
                require(len(assignments) == 3 and set(assignments[:2]) == {"Byte","Pico"}
                        and assignments[2] == "Atlas", "HTTP 未按预期并行派发再汇总")
                require([e.get("driftSeconds") for e in events if e["type"] == "mcp"] == [42], "漏掉测量")
                last = [e for e in events if e["type"] == "message"][-1]
                self.say("web final", last["text"][:180])
                require(last["agent"] == "Atlas" and "42" in last["text"] and last["text"].startswith("@林一"),
                        "HTTP 缺少最终汇总")
                require([e["state"] for e in events if e["type"] == "plan"][-1] == "done", "分工未正常结束")
                with closing(sqlite3.connect(path)) as db:
                    require(not db.execute("SELECT 1 FROM config").fetchone(), "配置被复制到研究库")
            finally:
                app.shutdown()
                thread.join()


CASES = {
    "web_join": (1, {}),
    "conditional_graph": (1, {}),
    "slots": (3, {"Byte": 3}),
    "atlas_request": (2, {}),
    "scoped_identity": (2, {}),
    "queued_context": (1, {}),
    "competing_edits": (2, {"Byte": 2, "Pico": 2}),
    "group_join": (2, {"Byte": 1, "Pico": 1}),
    "lock_wait": (1, {}),
}


def main():
    parser = argparse.ArgumentParser(description="使用独立配置的 DeepSeek Flash，产生实际调用费用。")
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("cases", nargs="*")
    args = parser.parse_args()
    names = list(dict.fromkeys(args.cases or CASES))
    if not set(names) <= CASES.keys():
        parser.error("用例可选 " + ", ".join(CASES))
    failed = []
    for name in names:
        limit, capacities = CASES[name]
        start = monotonic()
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            local = Store(root / "live.sqlite3", profile_path=PROFILE)
            local.credentials()
            members = None
            if name == "scoped_identity":
                members = {key: demo.PythonAgent("Byte", "开发") for key in ("B1", "B2")}
            with closing(Scheduler(local, capacities, global_limit=limit, members=members)) as q:
                trial = Trial(q, root)
                trial.say("BEGIN", name)
                q.start()
                try:
                    getattr(trial, name)()
                    trial.say("PASS", name, round(monotonic() - start, 1), "s")
                except Exception as exc:
                    failed.append(name)
                    trial.say("FAIL", name, type(exc).__name__, str(exc)[:180])
                    for (task,) in trial.rows("SELECT id FROM tasks"):
                        q.stop(task)
                finally:
                    if name != "web_join":
                        trial.trace()
    print("live cases", len(names), "failed", failed)
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main())
