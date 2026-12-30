// Keep the user's choice while another member posts or the chat re-renders.
const routingDrafts = new Map();
function intentHint(g, field) {
  const hint = $("#intentHint");
  if (!hint) return;
  const text = field.value.trim();
  const people = mentionedAgents(text, g);
  hint.hidden = true;
  if (!people.length || !withoutTags(text, g) || text.startsWith("/")) return;
  const { kind, t } = inferIntent(g, text, people);
  if (kind === "chat" || kind === "closed") return;
  const label = kind === "clarify" ? "发送后选择任务" : intentLabels[kind];
  hint.innerHTML = icon(kind === "create" ? "plus" : kind === "clarify" ? "circle-help" : "corner-down-right", 14) +
    `<span class="cut">${label}${t ? " · " + esc(t.title) : ""}</span>`;
  hint.hidden = false;
}
function receipt(m, t, index) {
  if (m.clarify && !m.answered && !m.retired)
    return `<div class="routing" data-route="${index}"><orbit-choice compact></orbit-choice>
      <div class="routeFooter"><small role="status"></small>${action("confirmRoute:" + index,"确认","check","primary")}</div></div>`;
  if (m.clarify && m.answered)
    return `<small class="answered">已选择 · ${esc(m.selection)}</small>`;
  if (m.change && t) {
    const reversible = m.change.stamp === changeStamp(t);
    const correct = reversible
      ? `<div class="routeActions">${action("undoIntent:" + index, "撤销", "undo-2", "textBtn")}${m.change.kind === "edit" ? action("convertIntent:" + index, "改为新任务", "", "textBtn") : ""}</div>`
      : "";
    return `<div class="receipt">${action("task:" + t.id, '<span class="cut">' + esc(t.title) + '</span>', "list-checks", "taskLink")}
      <span class="receiptState">${icon("check", 13)}${m.change.label}</span>${correct}</div>`;
  }
  if (m.reverted) return '<small class="answered">已撤销</small>';
  if (m.offer != null && !current().messages[m.offer]?.created)
    return `<div class="offer">${t ? action("task:" + t.id, '<span class="cut">' + esc(t.title) + '</span>', "list-checks", "taskLink") : ""}
      ${action("createIntent:" + index, "转为新任务", "plus", "textBtn")}</div>`;
  return "";
}
function routeOptions(g, m) {
  const list = m.clarify.ids.map((id) => taskOf(id, g)).filter((t) => t && live(t));
  const choices = list.map((t, i) => ({
    t, name: (i + 1) + ". " + t.title + " · " + phases[t.state],
  }));
  choices.push({ name: "创建新任务", kind: "create" }, { name: "仅在群里讨论", kind: "chat" });
  return choices;
}
function configureRoutes(g, bottom) {
  for (const box of $$(".routing")) {
    const m = g.messages[box.dataset.route];
    const choices = routeOptions(g, m);
    const control = box.querySelector("orbit-choice");
    const hint = box.querySelector("small");
    const button = box.querySelector(".primary");
    const cached = routingDrafts.get(m.request);
    const selected = choices.findIndex((x) => (x.t?.id || x.kind) === cached?.id);
    control.configure({
      title: intentLabels[m.clarify.kind] + " · 请选择一项",
      options: choices.map((x) => x.name),
      placeholder: "或者输入任务名、序号…", limit: 80,
    }, selected >= 0 ? { checked: [String(selected)] } : cached?.draft || {});
    // Shadow styles load after the chat's first layout. Keep the last question visible.
    if (bottom && m === g.messages.at(-1)) {
      const stream = $(".stream");
      const sheet = control.shadowRoot.querySelector("link");
      sheet.addEventListener("load", () => {
        if (box.isConnected) stream.scrollTop = stream.scrollHeight;
      }, { once: true });
    }
    function sync() {
      const answer = control.answers[0];
      const item = choices.find((x) => x.name === answer);
      routingDrafts.set(m.request, item ? { id: item.t?.id || item.kind } : { draft: control.draft });
      button.disabled = !answer;
      hint.textContent = answer ? "" : "确认前不会调整任务";
    }
    control.addEventListener("choice-change", sync);
    sync();
  }
}
function confirmRoute(g, index) {
  const m = g.messages[index];
  if (!m?.clarify || m.answered || m.retired) return;
  const box = $('div[data-route="' + index + '"]');
  const answer = box.querySelector("orbit-choice").answers[0];
  if (!answer) return;
  const choices = routeOptions(g, m);
  const number = answer.match(/^第?(\d+)[个项]?$/);
  let item = choices.find((x) => x.name === answer);
  if (!item && number) item = choices.filter((x) => x.t)[Number(number[1]) - 1];
  if (!item) {
    const matching = taskMatches(g.tasks.filter(live), answer);
    if (matching.length === 1) item = { t: matching[0] };
    else if (/新建|新任务|另开/.test(answer)) item = { kind: "create", name: "创建新任务" };
  }
  if (!item) {
    box.querySelector("small").textContent = "没有唯一匹配，请选择上面的选项";
    return;
  }
  routingDrafts.delete(m.request);
  m.answered = true;
  m.selection = item.t?.title || item.name;
  const { ids, ...request } = m.clarify;
  if (item.kind === "chat") {
    post(g, m.who, "@林一 好的，只讨论，不改动任务。", { offer: request.origin });
    return update(true);
  }
  if (item.kind === "create") return createFromChat(g, request);
  applyIntent(g, request, item.t);
}
function openRoutingQuestion(g, m) {
  if (innerWidth <= 1080) details = false;
  chooseGroup(g);
  const card = $('div[data-route="' + g.messages.indexOf(m) + '"]');
  card?.scrollIntoView({ block: "center" });
}

function tryMessages(g) {
  const t = g.tasks.find((x) => live(x) && x.kind === "cover") || g.tasks.find(live);
  const who = agent(t?.owner || g.members.find((id) => id !== g.lead) || g.lead);
  const other = g.members.map(agent).find((a) => a.id !== who.id && a.id !== g.lead) || agent(g.lead);
  const msg = (txt) => "@" + who.name + " " + txt;
  const start = g.mode === "host" ? [
    "@" + nameOf(g.lead) + " 规划一份文件搜索的 SDD",
    "@" + nameOf(g.lead) + " 分别调研桌面端的搜索体验",
  ] : [];
  if (t?.steps) return [
    msg("现在做到哪里了？"),
    msg("补充一个离线收消息的场景"),
    msg(t.state === "paused" ? "继续执行" : "这个先停一下"),
    "@" + nameOf(g.lead) + " 目前进度怎么样了？",
    msg("另外帮我写一个性能测试计划"),
    ...start,
  ];
  return [
    msg("把背景改成落日橙"),
    msg("标题换成盛夏来信"),
    msg("把山往右移一点"),
    msg("现在做到哪里了？"),
    msg("为什么选择蓝色？"),
    "@" + other.name + " 你觉得 " + who.name + " 这个设计怎么样？",
    msg(t?.state === "paused" ? "继续执行" : "这个先停一下"),
    msg("另外帮我设计一个 Logo"),
    ...start,
  ];
}
function exampleMenu(g) {
  return '<small class="menuTitle">选一句填入输入框，发送前可以编辑</small>' +
    tryMessages(g).map((s, i) => action("example:" + i, esc(s), "", "option sample")).join("") +
    action("multiDemo", "在新群体验多任务选择", "plus", "option sampleMore");
}
function fillExample(g, text) {
  const input = $("#draft");
  closePicker();
  input.value = text;
  input.focus();
  input.dispatchEvent(new Event("input"));
}
function multiTaskDemo() {
  const copy = copyDemoGroup();
  const base = copy.tasks[0];
  copy.name = nameOf(base.owner) + " 的设计工作室";
  for (const title of ["官网首页设计", "活动宣传海报"]) {
    const t = {
      id: uid(), title, goal: "准备" + title + "的主视觉", mode: "host", kind: "cover",
      owner: base.owner, lead: base.lead, state: "review", prep: [], memory: [],
      history: [], versions: [{ by: base.owner, heading: title, tone: "blue", time: now() }],
    };
    noteEvent(t, assignee(t) + " 提交首版，等待审核");
    copy.tasks.push(t);
  }
  post(copy, base.owner, "@林一 我手上的三项设计都出了初稿，先改哪一个？", { sent: true });
  db.groups.unshift(copy);
  chooseGroup(copy);
  fillExample(copy, "@" + assignee(base) + " 把背景改成橙色");
}
