const storageKey = "orbit-v2.1-questions";
let db = initial,
  signed = false,
  storage = true;
try {
  db = JSON.parse(localStorage.getItem(storageKey)) || initial;
  signed = sessionStorage.orbitDemoV2 === "demo";
} catch {
  storage = false;
}
// V2.1 stored handoffs inside a task. Restore them directly after the plan.
// Some pending questions and undo receipts refer to the old message indexes.
function restoreGroupMessages(state) {
  for (const g of state.groups) {
    const legacy = new Map(g.tasks.filter((t) => t.thread?.length).map((t) => [t.id, t]));
    if (!legacy.size) continue;
    const messages = [], indexes = [];
    for (const m of g.messages) {
      indexes.push(messages.length);
      messages.push(m);
      const t = legacy.get(m.plan);
      if (!t) continue;
      for (const [who, text] of t.thread) {
        messages.push({ who, text, time: m.time, topic: t.id, collaboration: true });
      }
      delete t.thread;
      legacy.delete(t.id);
    }
    for (const m of g.messages) {
      if (m.offer != null) m.offer = indexes[m.offer];
      if (m.change) m.change.origin = indexes[m.change.origin];
      if (m.clarify) m.clarify.origin = indexes[m.clarify.origin];
    }
    g.messages = messages;
  }
}
restoreGroupMessages(db);
includeCollaborationDemo(db);
includePetDemo(db);
setupLibrary(db);
function save() {
  try {
    const stored = JSON.parse(localStorage.getItem(storageKey));
    if (storage && stored && stored.revision !== db.revision) {
      loadChangedState(stored);
      return;
    }
    db.revision = uid();
    localStorage.setItem(storageKey, JSON.stringify(db));
  } catch {
    storage = false;
    toast("本地存储不可用，本次更改仅在当前页面保留");
  }
}
// Reject stale writes when a second tab advances the same workspace.
function loadChangedState(state) {
  const openId = db.current;
  for (const timer of runTimers.values()) clearTimeout(timer);
  runTimers.clear();
  restoreGroupMessages(state);
  includeCollaborationDemo(state);
  includePetDemo(state);
  setupLibrary(state);
  db = state;
  if (db.groups.some((g) => g.id === openId)) db.current = openId;
  pendingGroup = null;
  if (modal.open) modal.close();
  if (signed) {
    render();
    resumeRuns();
    toast("另一页面更新了任务，已同步最新状态");
  }
}
window.addEventListener("storage", (e) => {
  if (e.key !== storageKey || !e.newValue || !storage) return;
  const state = JSON.parse(e.newValue);
  if (state.revision !== db.revision) loadChangedState(state);
});
const current = () => db.groups.find((g) => g.id === db.current);
const agent = (id) =>
  db.agents.find((a) => a.id === id) ||
  db.groups
    .flatMap((g) => g.tasks.flatMap((t) => t.temporary || []))
    .find((a) => a.id === id);
const nameOf = (id) => agent(id)?.name || "林一";
const now = () =>
  new Date().toLocaleTimeString("zh-CN", {
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
const taskOf = (id, g = current()) => g.tasks.find((t) => t.id === id);
const live = (t) => !["done", "cancelled"].includes(t.state);
const last = (t) => t.versions.at(-1);
const modeLabel = (g) => tabLabel(g.mode);
const pending = () =>
  db.groups.flatMap((g) => [
    ...openQuestions(g).map((m) => ({ g, m })),
    ...g.tasks.filter(needsUser).map((t) => ({ g, t })),
  ]);
const assignee = (t) => nameOf(t.owner);
const heading = (t) => t.steps ? t.title : (t.kind === "cover" ? "主视觉设计" : "整理交付稿");
const ownerName = (t) => (t.mode === "manual" ? "我" : nameOf(t.lead));
const fileName = (t, v = t.versions.length) =>
  t.title + " · v" + v + (t.kind === "cover" ? ".svg" : ".md");
const badge = (s) =>
  `<span class="status ${s}"><span></span>${phases[s]}</span>`;
const noteEvent = (t, txt) => {
  t.time = now();
  t.history.push([t.time, txt]);
};
function post(g, who, text, extra = {}) {
  g.messages.push({ who, text, time: now(), ...extra });
}
function memoryFor(g, id) {
  const a = agent(id);
  return (profileFor(a,g.path) || a).useMemory === false ? [] : g.notes.map((n) => n.body);
}
let library = false,
  side = innerWidth > 760,
  details = innerWidth > 1080,
  picker = "",
  drafts = {},
  attachments = {},
  pendingGroup = null;
let tab = "chat",
  flowId = "",
  expandedPin = false,
  chosenInbox = false,
  conversations = {};
function update(end = false) {
  save();
  if (!signed) return;
  const draft = $("#draft"),
    wasTyping = draft === document.activeElement,
    start = draft?.selectionStart,
    finish = draft?.selectionEnd;
  render(end);
  if (wasTyping && $("#draft") && !modal.open) {
    $("#draft").focus();
    $("#draft").setSelectionRange(start, finish);
  }
}
const runTimers = new Map();
function schedule(g, t) {
  clearTimeout(runTimers.get(t.id));
  runTimers.delete(t.id);
  // Staged examples advance on demand so their queues remain visible between visits.
  if (t.state !== "running" || !signed || t.steps?.some((s) => !s.done)) return;
  const run = t.run;
  runTimers.set(
    t.id,
    setTimeout(() => finishRun(g, t, run), Math.max(0, t.due - Date.now())),
  );
}
function resumeRuns() {
  for (const g of db.groups) for (const t of g.tasks) schedule(g, t);
}
function queue(g, t) {
  t.state = "running";
  delete t.pausedFrom;
  t.run = uid();
  t.due = Date.now() + 9500;
  t.memory = memoryFor(g, t.owner);
  schedule(g, t);
}
function generateDraft(t) {
  if (petProject(t)) return petReport(t);
  const a = agent(t.owner);
  const lines = [
    "# " + t.title,
    "",
    "## 任务目标",
    t.goal,
    "",
    "## 分工",
    ...(t.steps || []).map((s) => "- " + nameOf(s.by) + " · " + s.name + "：" + s.result),
    ...t.prep.map((p) => "- " + nameOf(p.by) + " · " + p.name + "：" + p.text),
    "- " + a.name + " · " + a.role + "：整理交付稿。",
    "",
    "## 验收清单",
    "- [ ] 逐项核对目标与交付范围",
    "- [ ] 核对材料和负责人",
    "- [ ] 记录修改意见与最终版本",
  ];
  if (t.preferences) {
    lines.push(
      "",
      "## 面向读者",
      t.preferences.single,
      "",
      "## 跟进信息",
      ...t.preferences.multi.map((item) => "- " + item + "：待填写"),
    );
  }
  if (t.source) lines.push("", "## 参考材料", t.source);
  if (t.memory.length)
    lines.push("", "## 群记忆", ...t.memory.map((n) => "- " + n));
  if (t.feedback?.length) lines.push("", "## 群内补充", ...t.feedback);
  if (t.edit?.trim()) lines.push("", "## 本轮修订要求", t.edit);
  if (t.mode === "auto")
    lines.push("", "仅自动校验清单格式，内容需要另行核实。");
  return lines.join("\n");
}
function finishRun(g, t, run) {
  if (
    !signed ||
    !db.groups.includes(g) ||
    t.state !== "running" ||
    t.steps?.some((s) => !s.done) ||
    run !== t.run
  )
    return;
  const inView = current() === g && !library && !chosenInbox;
  const closeToEnd =
    $(".stream") &&
    $(".stream").scrollHeight -
      $(".stream").scrollTop -
      $(".stream").clientHeight <
      80;
  const v = { by: t.owner, time: now(), note: versionNote(t, t.edit), memory: t.memory };
  if (t.kind === "cover")
    Object.assign(v, {
      tone: t.tone || "blue",
      heading: t.heading || "夏日漫游",
      details: t.preferences?.multi,
      mountainX: t.mountainX,
    });
  else v.text = generateDraft(t);
  t.versions.push(v);
  const ask = t.mode !== "auto" && t.versions.length === 1 && t.askUser;
  t.state = ask ? "asking" : "review";
  schedule(g, t);
  noteEvent(t, assignee(t) + " 提交 v" + t.versions.length);
  post(
    g,
    t.owner,
    ask
      ? promptText(t.kind)
      : t.kind === "cover"
        ? t.versions.length > 1
          ? "@林一 我按反馈调整了横幅，请检查新版。"
          : "@林一 横幅初稿已完成，等你确认。"
        : petProject(t) ? "@林一 预览版的开发演练记录已整理，请检查分支选择和验收项。"
        : t.mode === "auto" ? "任务清单已整理，正在校验格式。" : "@林一 清单已整理，请确认分工和验收项。",
    { result: t.id, v: t.versions.length },
  );
  if (
    t.mode === "auto" &&
    v.text &&
    v.text.includes(t.goal) &&
    v.text.includes("## 分工") &&
    v.text.includes("- [ ] ")
  )
    deliver(g, t, true);
  if (!inView) g.unread = true;
  // A background completion must not dismiss an open participant or task picker.
  const menu = picker;
  const query = $(".popup")?.dataset.query;
  const choice = $(".popup .chosen")?.dataset.act;
  update(inView && closeToEnd && !menu);
  if (menu && $("#draft") && (menu !== "intervention" || current().tasks.some(live))) {
    showPicker(menu, query);
    const selected = $$(".popup button").find((b) => b.dataset.act === choice);
    if (selected) {
      $(".popup .chosen")?.classList.remove("chosen");
      selected.classList.add("chosen");
      selected.scrollIntoView({ block: "nearest" });
    }
  }
  if (inView && modal.open && modal.dataset.watch === t.id) showTask(t);
}
function deliver(g, t, automatic = false) {
  if (t.state !== "review") return;
  t.state = "done";
  last(t).approved = automatic ? "格式校验" : "林一";
  const who = automatic
    ? "清单格式符合要求"
    : "林一已通过 v" + t.versions.length;
  noteEvent(t, who + "，已标记为最终版");
  post(
    g,
    t.mode === "manual" ? t.owner : t.lead,
    who + "，可以在任务详情里查看和下载最终版。",
    { delivery: t.id },
  );
}
function showLatestChat(g) {
  return g.tasks.some(petProject) || g.messages.some(m => m.sent || m.delivery || m.v > 1);
}
function navigate(toLibrary, next = "chat") {
  library = toLibrary;
  chosenInbox = false;
  tab = next;
  jobFilter = "all";
  expandedPin = false;
  expandedAgent = "";
  if (innerWidth <= 760) side = false;
  if (innerWidth <= 1080) details = false;
  const latest = !library && tab === "chat" && showLatestChat(current());
  render(latest);
  if (!latest && $(".stream")) $(".stream").scrollTop = 0;
}
function chooseGroup(g, next = "chat") {
  modal.close();
  db.current = g.id;
  g.unread = false;
  save();
  navigate(false, next);
}
function pendingId(t) {
  return [t.id, t.state, t.versions.length, t.run, t.mode].join("|");
}
function guard(t, key) {
  if (!current().tasks.includes(t) || pendingId(t) !== key) {
    modal.close();
    toast("任务已更新，请查看最新状态");
    return false;
  }
  return true;
}
