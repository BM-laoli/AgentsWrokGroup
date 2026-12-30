// A staged project. Only jobs actually dispatched by a decision enter t.steps.
// The graph can also show the unassigned alternatives from the same rules.
const petMemberIds = [0, 6, 4, 1, 5];
const petTeam = petMemberIds.map(i => "a" + i);
const petProject = (t) => t?.layout === "pet";
const petProbe = (s) => s.key === "clock" || !!s.round;
function petTest(round, dependency) {
  return { key: "test" + round, round, by: "a5", needs: [dependency],
    name: round === 1 ? "首轮联调" : "第 " + round + " 轮复测", expected: "暂停、休息和表情实测记录" };
}
function newPetRun(g, id, time, names, roster = db.agents) {
  const run = g.tasks.filter(petProject).length + 1;
  const title = "番茄土豆 · 桌面宠物" + (run > 1 ? " #" + run : "");
  const goal = "用 PyServer + PyQt5 从零开发番茄土豆桌宠。专注 25 分钟、休息 5 分钟，能暂停、拖动，电脑唤醒后计时要准。";
  const t = { id, title, goal, layout: "pet", kind: "text", mode: "host", state: "running",
    lead: "a0", owner: "a0", time, memory: g.notes.map(n => n.body), prep: [], versions: [],
    history: [], requests: [], steps: [
      { key: "scope", name: "确定最小可用版本", by: "a0", result: "25 / 5 分钟，支持暂停、拖动和休眠恢复。" },
      { key: "clock", name: "搭建 PyServer 计时服务", by: "a6", needs: ["scope"], expected: "休眠唤醒后的计时误差" },
      { key: "art", name: "绘制土豆表情", by: "a1", needs: ["scope"], result: "待机、专注、休息三套透明图和状态映射表。" },
      { key: "desktop", name: "组装 PyQt5 桌宠", by: "a4", needs: ["sync", "art"],
        result: "透明置顶窗口已接入计时事件，支持拖动、暂停和表情切换。" },
      petTest(1, "desktop"),
    ] };
  g.tasks.unshift(t);
  g.messages.push({ who: "me", time, text: "@" + names("a0") + " " + goal });
  if (!planFor(g,t,petTeam,time,roster)) dispatchPet(g,t,time,names,roster);
  return t;
}
function dispatchPet(g,t,time = now(),names = nameOf,roster = db.agents) {
  const id = t.id;
  t.steps[0].done = true;
  t.state = "running";
  t.history.push([time,names("a0") + " 已拆分计时服务和桌宠美术"]);
  g.messages.push(
    { who:"a0", time, topic:id, collaboration:true, text:"@" + names("a6") + " 搭 PyServer 计时服务，@" + names("a1") + " 同时画表情。@" + names("a5") + " 根据唤醒误差决定下一步。" },
    { who:"a1", time, topic:id, collaboration:true, text:"@" + names("a4") + " 我先画三套表情，专注时戴番茄帽，休息时趴下睡觉。" },
  );
  checkPetTool(g,t,t.steps[1],time,roster);
}
function includePetDemo(state) {
  if (!state.agents.some(a => a.id === "a6")) {
    let name = "Byte", i = 1;
    while (state.agents.some(a => a.name.toLowerCase() === name.toLowerCase())) name = "Byte" + (++i);
    state.agents.push({ id: "a6", name, role: "Python 后端", color: 6, model: models[1],
      prompt: "负责 Python 服务、计时状态和接口联调，提交可复现的测量结果。" });
  }
  const old = state.groups.find(g => g.id === "potato-lab");
  if (old) {
    // Only upgrade the pristine four-message seed. Preserve real activity and older runs.
    const t = old.tasks[0];
    if (old.tasks.length!==1 || t?.id!=="pet-start" || t.requests || t.state!=="running"
      || old.messages.length!==4 || t.history.length!==1 || t.steps.slice(1).some(s=>s.done)
      || old.messages.some(m=>m.sent || m.request || m.answered) || !petTeam.every(id=>old.members.includes(id))) return;
    old.tasks.length=0;
    old.messages.length=0;
    newPetRun(old,"pet-start","10:32",id=>state.agents.find(a=>a.id===id).name,state.agents);
    return;
  }
  const g = Object.assign(group("potato-lab", "番茄土豆桌宠", "~/Projects/TomatoPotato", petMemberIds),
    freshGroup(), { mode: "host" });
  newPetRun(g, "pet-start", "10:32", id => state.agents.find(a => a.id === id).name,state.agents);
  state.groups.push(g);
}

const petClockCases = [
  { id: "drift", label: "是 · 超过 1 秒", by: "a6", name: "修正休眠计时", output: "唤醒误差 ≤ 1 秒", result: "改按截止时间恢复剩余秒数，复测误差 0.2 秒。" },
  { id: "stable", label: "否 · 误差达标", by: "a4", name: "接入计时信号", output: "Qt 计时信号", result: "沿用现有计时服务，已将状态快照转为 Qt 信号。" },
];
const petTestCases = [
  { id: "timer", label: "CASE · 计时", by: "a6", name: "修复暂停扣时", output: "暂停期间剩余时间不变", result: "暂停时冻结剩余时长，恢复后重新计算截止时间。" },
  { id: "face", label: "CASE · 表情", by: "a1", name: "修正表情映射", output: "休息时切换到睡眠帧", result: "已将 break 映射到睡眠帧，清除上一状态的缓存图。" },
  { id: "pass", label: "CASE · 通过", by: "a4", name: "打包桌面预览版", output: "启动与资源清单", result: "已整理 PyServer 启动顺序、PyQt5 入口和资源清单。" },
];
const petSamples = [
  { pausedLoss: 0, face: "focus", title: "休息时仍戴着番茄帽", detail: "服务发出 break，桌宠仍显示 focus。暂停计时正常。" },
  { pausedLoss: 10, face: "sleep", title: "暂停 10 秒却少了 10 秒", detail: "暂停前剩 15:00，恢复后只剩 14:50。表情正常。" },
  { pausedLoss: 0, face: "sleep", title: "计时和表情都正常", detail: "暂停前后均为 15:00，进入休息后切换到睡眠帧。" },
];
function petGate(step) {
  const clock = step.key === "clock";
  const choices = clock ? petClockCases : petTestCases;
  let selected;
  if (step.sample) {
    const s = step.sample;
    const id = clock ? (Math.abs(s.drift) > 1 ? "drift" : "stable")
      : s.pausedLoss > 0 ? "timer" : s.face !== "sleep" ? "face" : "pass";
    selected = choices.find(c => c.id === id);
  }
  return {
    by: clock ? "a5" : "a0", gate: clock ? "IF" : "SWITCH",
    name: clock ? "误差超过 1 秒？" : "第 " + step.round + " 轮问题归属",
    choices, selected, key: clock ? "sync" : "route" + step.round,
  };
}
function petJobs(t) {
  const steps = new Map(t.steps.map(s => [s.key, s]));
  return t.steps.map((s, index) => {
    const inputs = (s.needs || []).map(key => steps.get(key) || { name: "计时误差判定" });
    const waits = inputs.filter(x => !x.done);
    const wait = waits.length ? { name: waits.map(x => x.name).join("、") } : null;
    const state = s.done ? "done" : !live(t) ? t.state : wait ? "queued"
      : requestFor(t)?.key === s.key ? taskPhase(t) : t.state;
    return { t, by: s.by, name: s.name, state, index, wait, inputs };
  });
}

function petOutput(g, t, step, index) {
  const clock = step.key === "clock", gate = petGate(step);
  const choices = clock ? [
    { drift: 42, title: "唤醒后慢了 42 秒", detail: "休眠 60 秒，倒计时只走了 18 秒。" },
    { drift: 0.2, title: "唤醒后误差 0.2 秒", detail: "休眠 60 秒，倒计时走了 59.8 秒。" },
  ] : petSamples;
  const suggested = step.round > 1 ? 2 : 0;
  dialog("模拟节点输出", `<div class="petOutput">
    <div>${bot(agent(step.by).color, 24)}<b>${esc(nameOf(step.by))} · ${esc(step.name)}</b></div>
    <p>选择一份${clock ? "测量记录" : "联调报告"}。${esc(nameOf(gate.by))} 会根据结果决定下一步，并在群里 @ 接手人。</p>
    ${choices.map((c,i) => `<label><input type="radio" name="sample" value="${i}" ${i === suggested ? "checked" : ""}>
      <span><b>${c.title}</b><small>${c.detail}</small></span></label>`).join("")}
    </div>`, "提交模拟输出", data => {
      if (current() !== g || t.steps[index] !== step || petJobs(t)[index].state !== "running") return "分工已更新，请重新打开节点。";
      const sample = choices[Number(data.get("sample"))];
      modal.close();
      advancePet(g, t, index, sample);
    });
}

function advancePet(g, t, index, sample) {
  const job = petJobs(t)[index], step = t.steps[index];
  if (job?.state !== "running") return;
  if (t.requests && !checkPetTool(g,t,step)) {
    modal.close();
    flowId = t.id;
    if (tab !== "chat") navigate(false);
    update(true);
    return;
  }
  if (petProbe(step) && !sample) return petOutput(g, t, step, index);
  const say = (who, text, extra) => post(g, who, text, { topic: t.id, collaboration: true, ...extra });
  const at = id => "@" + nameOf(id) + " ";
  step.done = true;
  noteEvent(t, nameOf(step.by) + " 完成「" + step.name + "」");
  let summary;
  if (petProbe(step)) {
    step.sample = sample;
    step.result = sample.title + "。" + sample.detail;
    const gate = petGate(step), pick = gate.selected;
    const next = { key: gate.key, by: pick.by, name: pick.name, needs: [step.key], result: pick.result };
    if (step.key === "clock") {
      t.steps.splice(t.steps.findIndex(s => s.key === "desktop"), 0, next);
    } else {
      t.steps.push(next);
      if (pick.id !== "pass") t.steps.push(petTest(step.round + 1, next.key));
    }
    const reason = {
      drift: "误差超过 1 秒，先修计时再接窗口。", stable: "误差在 1 秒以内，可以直接对接。",
      timer: "服务端多扣了暂停时间。", face: "计时正常，休息事件和表情对不上。", pass: "暂停和休息切换都通过了。",
    }[pick.id];
    say(step.by, at(gate.by) + step.result);
    summary = nameOf(gate.by) + " → " + at(pick.by) + pick.name;
    noteEvent(t, gate.gate + " · " + sample.title + " → " + summary);
    say(gate.by, reason + at(pick.by) + "请" + pick.name + "。" +
      (step.round && pick.id !== "pass" ? "修好后交给 " + nameOf("a5") + " 复测。" : ""),
      { decisionKey: step.key });
  } else {
    const next = petJobs(t).find(j => j.state === "running" && j.inputs.includes(step));
    const waiting = petJobs(t).find(j => j.state === "queued" && j.inputs.includes(step));
    const request = next && (t.steps[next.index].round ? "开始" : "") + next.name;
    const handoff = next ? (next.by === step.by ? "接下来我会" : at(next.by) + "请") + request + "。"
      : waiting ? "还要等「" + waiting.wait.name + "」。" : "";
    say(step.by, step.result + handoff);
    summary = handoff || step.name + "已完成";
  }
  flowId = t.id;
  if (t.steps.every(s => s.done)) {
    finishRun(g, t, t.run);
  } else {
    update(tab === "chat" && !modal.open);
    if (modal.open && modal.dataset.watch === t.id) showTask(t);
  }
  toast(summary);
}

function petRestart(g) {
  const missing = petTeam.filter(id => !g.members.includes(id));
  if (missing.length) return toast("请先在群里添加 " + missing.map(nameOf).join("、"));
  dialog("再演练一次", "<p>从头测试另一组输出。将在本群新建一项独立协作，保留之前的消息和进度。</p>", "开始新演练", () => {
    const problem = planProblem({owner:"a0",lead:"a0",steps:petTeam.map(by=>({by}))});
    if (problem) return nameOf(problem.by) + " " + problem.reason + "，请先调整该 Agent。";
    const task = newPetRun(g, uid(), now(), nameOf);
    modal.close();
    flowId = task.id;
    jobFilter = "all";
    expandedPin = false;
    update(true);
  });
}
function petDecisionLink(t, key) {
  const s = t.steps.find(x => x.key === key);
  if (!s?.sample) return "";
  const gate = petGate(s);
  return `<button class="petTrace" data-act="petGraph:${t.id}:${key}" title="定位到这次判断">
    <b>${gate.gate}</b><span class="cut">${gate.selected.label.replace("CASE · ", "")}</span>${icon("arrow-right", 13)}
    <span class="cut">${esc(gate.selected.name)}</span>${icon("git-branch", 13)}</button>`;
}
function petConsole(g) {
  const t = g.tasks.find(x => petProject(x) && x.id === flowId) || g.tasks.find(petProject);
  if (!t || t.state === "planning") return "";
  const open = petJobs(t).filter(j => j.state === "running");
  return `<section class="petConsole" aria-label="桌宠开发演练">
    <header><img src="./assets/potato.svg" width="36" height="36" alt="">
      <div class="grow"><strong>${esc(t.title)}</strong><small>PyServer + PyQt5 · 开发演练</small></div>
      ${action("petGraph:" + t.id, "流程图", "git-branch", "textBtn")}</header>
    ${open.map(j => `<div class="petNow">${bot(agent(j.by).color, 22)}<span class="cut">${esc(nameOf(j.by))}</span>
      <b class="grow cut">${esc(j.name)}</b>${simulateButton(j)}</div>`).join("")}
    ${!open.length ? `<div class="petNow">${badge(taskPhase(t))}<span class="grow"></span>${action("task:" + t.id, "任务详情", "arrow-up-right", "textBtn")}</div>` : ""}
    <footer>${action("petRestart", "再演练一次", "rotate-ccw", "textBtn")}</footer>
  </section>`;
}
function petReport(t) {
  const lines = ["# " + t.title + " · 开发演练记录", "", t.goal, "",
    "本次为静态模拟，以下为协作记录和验收步骤。", "", "## 分工与实际路线"];
  if (t.proposal || t.requests?.length) {
    lines.push(...t.history.filter(([,line])=>/计划|授权|依赖/.test(line)).map(([time,line])=>"- " + time + " · " + line));
  }
  for (const s of t.steps) {
    lines.push("- " + nameOf(s.by) + " · " + s.name + "：" + s.result);
    if (s.sample) {
      const gate = petGate(s);
      lines.push("  - " + gate.gate + " · " + nameOf(gate.by) + " 判断「" + gate.selected.label +
        "」→ @" + nameOf(gate.selected.by) + " " + gate.selected.name);
    }
  }
  lines.push("", "## 预览版验收清单", "- [ ] 检查 PyServer 启动后 PyQt5 可读取计时快照",
    "- [ ] 休眠 60 秒后唤醒，误差不超过 1 秒", "- [ ] 暂停 10 秒再继续，剩余时间不变",
    "- [ ] 25 分钟专注结束后进入 5 分钟休息，土豆切换到睡眠帧");
  if (t.feedback?.length) lines.push("", "## 群内补充", ...t.feedback);
  if (t.edit?.trim()) lines.push("", "## 本轮修订要求", t.edit);
  return lines.join("\n");
}
