function desktopBar() {
  return `<header class="desktopBar">
    <div class="deskBrand">${brand}<small>V2.1</small></div>
    <button class="deskSearch" data-act="search" aria-label="搜索工作台">${icon("search", 14)}<span>搜索工作台</span><kbd>${/Mac/.test(navigator.platform) ? "⌘" : "Ctrl"} K</kbd></button>
    <div class="deskAccount"><small>静态体验版</small>${btn("help", "circle-help", "体验指南", "icon", 16)}
      <span class="userLabel">${me(24)}林一</span>${btn("logout", "log-out", "退出登录", "icon", 16)}</div>
  </header>`;
}
function sidebar(showRooms) {
  const pendingCount = pending().length;
  const item = (key, symbol, title, label, selected, count = 0) =>
    `<button class="railItem ${selected ? "current" : ""}" data-act="${key}" title="${title}" aria-label="${title}${count ? " " + count : ""}" ${selected ? 'aria-current="page"' : ""}>
      ${icon(symbol, 18)}<span>${label}</span>${count ? `<b>${count}</b>` : ""}</button>`;
  return `<aside class="side${showRooms ? "" : " railOnly"}" ${side ? "" : "hidden"}>
    <nav class="deskRail" aria-label="工作台">
      ${btn("side", "panel-left", "收起导航", "icon", 17)}
      ${item("home", "messages-square", "群聊", "群聊", showRooms)}
      ${item("inbox", "inbox", "待我确认", "待确认", chosenInbox, pendingCount)}
      ${item("library", "bot", "Agent 管理", "Agent", library)}
    </nav>
    ${showRooms ? `<div class="roomList">
      <div class="roomHead"><b>我的群聊</b><small>${db.groups.length}</small>${btn("newgroup", "plus", "创建群聊", "primary", 16)}</div>
      <div class="list">${db.groups.map(groupRow).join("")}</div>
    </div>` : ""}
  </aside>`;
}
function message(m, g, index, latest) {
  const status = latest && m.who !== "me" ? activity(g, m.who) : null;
  const mine = m.who === "me",
    a = agent(m.who);
  const t = taskOf(m.plan || m.result || m.ref || m.delivery || m.topic, g);
  const avatar = mine ? me(36) : g.members.includes(a.id) || (a.temporary && t && live(t))
    ? `<button class="senderAvatar" data-act="reply:${index}" aria-label="回复 ${esc(a.name)} 的这条消息" title="引用并回复 @${esc(a.name)}">${bot(a.color, 37)}</button>`
    : bot(a.color, 37);
  return `<div class="msg ${mine ? "mine" : ""}" data-message="${index}">${avatar}
 <div class="body ${m.result || m.proposal || m.toolRequest!=null || (m.clarify && !m.answered) ? "sized" : ""}">
 ${mine ? "" : `<div class="title${status?.label ? " hasWork" : ""}">${chatName(g, a.id, a.temporary || m.collaboration ? t : null)}${g.lead === a.id ? '<span class="badge">主 Agent</span>' : ""}<time>${esc(m.time)}</time>${status?.label || ""}</div>${status?.detail || ""}`}
 <div class="bubble">${m.quote ? `<div class="quotation cut">${esc(m.quote)}</div>` : ""}${tags(m.text, g, t)}${m.file ? "<div>" + icon("paperclip", 15) + " " + esc(m.file) + "</div>" : ""}</div>
 ${m.proposal ? planCard(t,m.proposal) : m.toolRequest!=null ? permissionCard(t,m.toolRequest) : ""}
 ${m.result ? resultCard(t, m.v) : m.delivery || m.ref || (m.plan && !m.proposal && (!live(t) || (g.tasks.length > 1 && !t.steps))) ? action("task:" + t.id, esc(t.title), "clipboard-list", "ref") : ""}
 ${m.topic && mine ? action("task:" + t.id, esc(t.title), "list-checks", "ref") : ""}
 ${m.inferred && t && live(t) ? action("stop:" + t.id, "取消新任务", "x", "textBtn") : ""}
 ${m.decisionKey && petProject(t) ? petDecisionLink(t, m.decisionKey) : ""}
 ${receipt(m, t, index)}
 ${m.request && !m.clarify ? (m.retired ? '<small class="answered">提问者已离开</small>' : m.answered ? '<small class="answered">已回复</small>' : action("reply:" + index, "回复 " + esc(a.name), "undo-2", "intervene respond")) : ""}
 <div class="msgTools">${btn("reply:" + index, "undo-2", "引用回复", "icon", 15)}${btn("convert:" + index, "list-todo", "转为任务", "icon", 15)}${btn("remember:" + index, "book-marked", "保存到群记忆", "icon", 15)}</div>
 </div></div>`;
}
function thread(g) {
  const latest = new Map(g.messages.map((m, i) => [m.who, i]));
  return g.messages.length
    ? g.messages.map((m, i) => message(m, g, i, latest.get(m.who) === i)).join("")
    : `<div class="empty">${mosaic(g)}<b>${esc(g.name)}</b><p>输入 @ 选择成员，或让 ${esc(agent(g.lead).name)} 来安排。</p><div class="row">${action("pick", "提及成员", "at-sign")}${newTaskButton()}</div></div>`;
}
function chat(g) {
  const ctx = contextOf(g);
  const t = topicOf(g);
  const free = !ctx.as && !t && ctx.reply == null;
  const hint = ctx.as ? "@ 其他成员，或 @林一 请用户介入…"
    : t ? "补充要求，@ 指定成员，默认发给 " + assignee(t) + "…"
    : ctx.reply != null ? "输入回复…"
    : {
      host: "@ 成员提要求、查进度，或直接输入新目标…",
      manual: "@ 成员沟通、派单或调整任务…",
      collab: "和成员讨论，选中消息可转为任务…",
      auto: "发送目标自动交付清单，或 @ 成员直接交流…",
    }[g.mode];
  return `<section class="chat">${pinnedWork(g)}<div class="stream"><div class="feed">${thread(g)}${petConsole(g)}</div></div>
 <div class="composewrap"><div class="compose"><div class="popup" hidden></div>
 ${conversationBar(g)}
 ${free ? '<div id="intentHint" class="intentHint" aria-live="polite" hidden></div>' : ""}
 ${attachments[g.id] ? `<button class="outline cut" data-act="remove" style="max-width:100%;margin-bottom:8px">${esc(attachments[g.id].title)}　×</button>` : ""}
 <textarea rows="2" id="draft" maxlength="3000" aria-label="群消息" placeholder="${esc(hint)}">${esc(drafts[g.id])}</textarea>
 <div class="between"><div class="row">${btn("attach", "paperclip", "附加文本文件（本地读取）", "icon", 18)}${btn("pick", "at-sign", "提及成员", "icon", 18)}${!ctx.as && !t ? btn("newtask", "list-todo", "新建任务", "icon", 18) : ""}
 ${!free ? "" : `<button class="mode" data-act="mode" title="设置新消息的调度方式">${icon(modes[g.mode][1], 15)}${modeLabel(g)}${icon("chevron-down", 14)}</button>`}
 ${free && g.tasks.some(live) ? `<button class="joinTask" data-act="join" aria-label="介入任务" title="介入任务">${icon("message-circle", 15)}介入</button>` : ""}
 ${free ? action("examples", "试试 @", "", "examples") : ""}</div>
 ${btn("send", "arrow-up", "发送消息", "primary send", 21)}</div></div></div></section>`;
}
function showPicker(kind, q = "") {
  picker = kind;
  const g = current(),
    pop = $(".popup");
  pop.hidden = false;
  pop.dataset.query = q;
  if (kind === "examples") pop.innerHTML = exampleMenu(g);
  else if (kind === "intervention") pop.innerHTML = interventionOptions(g.tasks.filter(live));
  else if (kind === "pick")
    pop.innerHTML =
      roster(g, topicOf(g))
        .filter((a) => a.id !== speakerOf(g) && a.name.toLowerCase().includes(q.toLowerCase()))
        .map(
          (a) =>
            `<button class="option" data-act="mention:${a.id}">${a.id === "me" ? me(30) : bot(a.color, 30)}<b class="cut">${esc(a.name)}</b>${a.id === g.lead ? '<span class="badge">主 Agent</span>' : ""}<small class="cut">${esc(a.role)}</small></button>`,
        )
        .join("") || "<small>没有匹配的群成员</small>";
  else if (kind === "slash")
    pop.innerHTML = action("slash", "新建任务", "list-todo", "option");
  else
    pop.innerHTML =
      `<small class="menuTitle">仅影响后续消息，已有任务单独管理</small>` +
      Object.entries(modes)
        .map(
          ([id, [name, symbol, desc]]) =>
            `<button class="option" data-act="setmode:${id}">${icon(symbol, 17)}<span class="grow">${name}<small class="cut">${esc(desc)}</small></span>${g.mode === id ? icon("check") : ""}</button>`,
        )
        .join("");
  pop.querySelector("button")?.classList.add("chosen");
}
function composer() {
  const g = current(),
    field = $("#draft");
  function resize() {
    field.style.height = "auto";
    field.style.height = field.scrollHeight + "px";
    $(".send").disabled = !field.value.trim() && !attachments[g.id];
    intentHint(g, field);
    if ($(".examples")) $(".examples").hidden = !!field.value;
    const assign = $(".compose [data-act=newtask]");
    if (assign) {
      const directed = mentionedAgents(field.value, g).length > 0;
      assign.classList.toggle("directed", directed);
      assign.title = directed ? "给点名的成员派单" : "新建任务";
      assign.setAttribute("aria-label", directed ? "派单" : "新建任务");
    }
  }
  field.oninput = () => {
    drafts[g.id] = field.value;
    resize();
    const match = field.value
      .slice(0, field.selectionStart)
      .match(/[@＠]([\p{L}\p{N}_-]*)$/u);
    if (match) showPicker("pick", match[1]);
    else if (field.value === "/" && !topicOf(g) && !contextOf(g).as) showPicker("slash");
    else closePicker();
  };
  field.onkeydown = (e) => {
    if (e.isComposing) return;
    if (
      picker &&
      ["ArrowUp", "ArrowDown", "Enter"].includes(e.key) &&
      !e.shiftKey
    ) {
      const options = $$(".popup button");
      if (options.length) {
        e.preventDefault();
        const n = options.indexOf($(".chosen"));
        if (e.key === "Enter") {
          options[Math.max(n, 0)].click();
          return;
        }
        const target =
          options[
            (n + (e.key === "ArrowUp" ? -1 : 1) + options.length) %
              options.length
          ];
        options.forEach((b) => b.classList.toggle("chosen", b === target));
        target.scrollIntoView({ block: "nearest" });
        return;
      }
    }
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  };
  resize();
}
function emptyDraft(g) {
  drafts[g.id] = "";
  if (attachments[g.id]) g.sources.unshift(attachments[g.id]);
  delete attachments[g.id];
  resetContext(g);
  db.groups = [g, ...db.groups.filter((x) => x !== g)];
}
// Suggested teammates are scoped to this task. They never change the Agent library.
function suggestedMembers(g) {
  const used = new Set(g.members.map((id) => agent(id).name));
  const role = (name, job, color, tip) => {
    while (used.has(name)) name += "助手";
    return {
      id: "temp" + uid(),
      role: job,
      name,
      color,
      prompt: tip,
      temporary: true,
    };
  };
  return [
    role("Iris", "资料整理", 6, "把来源和待补材料分开列出，缺失处保留空项。"),
    role("Theo", "验收设计", 5, "列出验收标准与失败条件，保留定稿确认步骤。"),
  ];
}
function assignments(g, owner, mode, people, helpers) {
  if (mode === "manual") return [];
  const team =
    helpers ??
    (people.length ? people : g.members)
      .filter((id) => id !== owner && id !== g.lead)
      .slice(0, 2)
      .map(agent);
  return team.map((a) => {
    const role = a.role;
    const text = a.temporary
      ? a.prompt
      : "从「" + role + "」角度核对范围，标出需要确认的条件。";
    return { by: a.id, name: role, title: role + " · 分工.md", text };
  });
}
function startTask({
  goal,
  title,
  mode,
  owner,
  helpers,
  people = [],
  source,
  kind = "text",
  tone = "blue",
  heading = "夏日漫游",
  fromDraft = false,
  askUser = mode === "host",
  origin,
}) {
  const g = current();
  const layout = mode === "host" && ["plan", "parallel"].includes(kind) ? kind : "";
  const prep = layout ? [] : assignments(g, owner, mode, people, helpers);
  const t = {
    id: uid(),
    goal,
    askUser: layout ? false : askUser,
    title,
    mode,
    owner,
    lead: g.lead,
    temporary: helpers?.filter((a) => a.temporary) || [],
    prep,
    layout,
    kind: layout ? "text" : kind,
    tone,
    heading,
    source: source ? [source.title, source.text].join("\n") : "",
    versions: [],
    history: [],
  };
  t.inferred = origin != null;
  if (layout) {
    t.workers = planWork(g,t,helpers,people);
    if (layout==="plan") delete t.steps[0].done;
  }
  const problem = planProblem(t);
  if (problem) {
    if (origin != null) {
      post(g,problem.by,"@林一 我"+problem.reason+"。可以在 Agent 设置里调整。");
      update(true);
    } else {
      const msg = nameOf(problem.by) + " " + problem.reason + "，请选择其他成员或调整 Agent 设置。";
      if (modal.open) $(".error").textContent=msg;
      else toast(msg);
    }
    return;
  }
  g.tasks.unshift(t);
  if (t.temporary.length)
    noteEvent(t, "本任务临时加入 " + t.temporary.map((a) => a.name).join("、"));
  if (origin != null) g.messages[origin].created = t.id;
  else post(g, "me", goal, {
    sent: true,
    quote: fromDraft ? quoteOf(g) : "",
    file: source?.title,
  });
  const participants = [owner, ...(t.steps || prep).map(s=>s.by)];
  if (mode!=="manual" && (!people.length || people.includes(t.lead))) participants.unshift(t.lead);
  if (!planFor(g,t,participants,now())) dispatchWork(g,t);
  if (fromDraft) emptyDraft(g);
  flowId = t.id;
  expandedPin = false;
  tab = "chat";
  chosenInbox = false;
  library = false;
  modal.close();
  update(true);
  $(".side .list").scrollTop = 0;
}
function dispatchWork(g,t) {
  const { mode, owner, title, layout, prep, kind } = t;
  noteEvent(t, ownerName(t) + " 分派给 " + assignee(t));
  if (layout) {
    if (layout==="plan") t.steps[0].done = true;
    announceWork(g, t, t.workers, t.inferred);
  } else {
    post(
      g,
      mode === "manual" ? owner : t.lead,
      (t.inferred ? "已新建「" + title + "」。" : "") +
      (prep.length ? prep.map((p) => "@" + nameOf(p.by)).join("、") + " 准备材料，" : "") +
        (mode === "manual" || owner === t.lead ? "我来整理。" : "@" + nameOf(owner) + " 负责整理。") +
        (mode === "auto" ? "清单格式通过后自动交付。" : "完成后等你审核。"),
      { plan: t.id, inferred: t.inferred },
    );
    for (const p of prep) {
      post(g, p.by, "@" + nameOf(owner) + " " + p.text, { topic: t.id, collaboration: true });
    }
    if (mode !== "manual" && owner !== t.lead) {
      post(g, owner, "@" + nameOf(t.lead) + " 我负责整理" +
        (kind === "cover" ? "横幅" : "任务清单") + "，完成后提交。",
        { topic: t.id, collaboration: true });
    }
  }
  queue(g,t);
}
function newTask({
  text = "",
  who = "",
  fromDraft = false,
  pointed = [],
} = {}) {
  const g = current(),
    prefill = fromDraft ? drafts[g.id] || "" : text;
  const mode = who ? "manual" : g.mode === "collab" ? "host" : g.mode;
  const attached = fromDraft ? attachments[g.id] : null;
  const list = attached ? [attached, ...g.sources] : g.sources;
  const suggested = suggestedMembers(g);
  const preferred =
    who ||
    pointed.find((id) => id !== g.lead) ||
    (mode === "manual" && pointed[0]) ||
    g.members.find((id) => id !== g.lead) ||
    g.lead;
  const candidates = [
    ...g.members.filter((id) => id !== g.lead).map(agent),
    ...suggested,
  ];
  const chosen = new Set([
    ...pointed,
    ...candidates
      .filter((a) => a.id !== preferred)
      .slice(0, 2)
      .map((a) => a.id),
  ]);
  dialog(
    fromDraft && mode === "host" && prefill
      ? esc(nameOf(g.lead)) + " 的分工建议"
      : "新建任务",
    `
 <label class="field" for="goal">任务目标</label><textarea id="goal" rows="3" name="goal" maxlength="3000" required placeholder="输入要交给团队的工作…">${esc(prefill)}</textarea>
 <div class="row"><div class="grow"><label class="field" for="newmode">调度方式</label><select name="newmode" id="newmode">${["manual", "host", "auto"].map((k) => `<option value="${k}" ${k === mode ? "selected" : ""}>${tabLabel(k)}</option>`).join("")}</select></div>
 <div class="grow">${personSelect(g, preferred)}</div></div>
 <div id="helpers">
 <div class="between caption"><b id="helperTitle">准备材料</b><small>临时角色仅参加本任务</small></div>
 <div class="teamPick">${candidates.map((a) => `<label><input type="checkbox" name="helper" value="${a.id}" ${chosen.has(a.id) ? "checked" : ""}>${bot(a.color, 26)}<div class="grow"><b class="cut">${esc(a.name)}${a.temporary ? " · 临时" : ""}</b><small class="cut">${esc(a.role)}</small></div></label>`).join("")}</div></div>
 <label class="field" for="kind">演示产出</label><select id="kind" name="kind"><option value="text">任务清单 · Markdown</option><option value="cover">旅行横幅 · SVG 模板</option><option value="plan">SDD · 按步骤推进</option><option value="parallel">调研 · 并行分工</option></select>
 <div id="artFields" hidden>${toneFields({ versions: [] })}</div>
 ${list.length ? `<label class="field" for="mat">参考材料</label><select id="mat" name="mat"><option value="">不引用</option>${list.map((x) => `<option value="${x.id}" ${x === attached ? "selected" : ""}>${esc(x.title)}</option>`).join("")}</select>` : ""}
 <label class="row access" id="askSetting"><input type="checkbox" name="askUser" checked>初稿完成后 @我，先询问偏好再定稿</label>
 <p class="reason" id="summary"></p>
 <small>静态版使用本地模板模拟执行。不会向模型发送材料。</small>`,
    "开始执行",
    (data) => {
      const goal = data.get("goal").trim(),
        kind = data.get("kind"),
        heading = data.get("heading").trim();
      if (!goal || (kind === "cover" && !heading))
        return "请完整填写目标和标题";
      const source = list.find((s) => s.id === data.get("mat"));
      const helpers = candidates.filter((a) =>
        data.getAll("helper").includes(a.id),
      );
      startTask({
        goal,
        helpers,
        askUser: data.has("askUser"),
        title: Array.from(goal).slice(0, 30).join(""),
        owner: data.get("owner"),
        mode: data.get("newmode"),
        kind,
        tone: data.get("tone"),
        heading,
        source,
        fromDraft,
      });
    },
  );
  function summary() {
    const m = $("#newmode").value;
    const kind = $("#kind");
    for (const option of kind.options) {
      option.disabled = option.value === "cover" ? m === "auto"
        : option.value !== "text" && m !== "host";
    }
    if (kind.selectedOptions[0].disabled) kind.value = "text";
    const planned = ["plan", "parallel"].includes(kind.value);
    $("#helperTitle").textContent = planned ? kind.value === "plan" ? "参与评审" : "共同调研" : "准备材料";
    $("#askSetting").hidden = m === "auto" || planned;
    $("#askSetting input").disabled = m === "auto" || planned;
    $("#artFields").hidden = $("#kind").value !== "cover";
    $("#heading").required = !$("#artFields").hidden;
    $("#helpers").hidden = m === "manual";
    for (const input of $$("#helpers input")) {
      input.disabled = m === "manual" || input.value === $("#owner").value;
      input.parentElement.hidden = input.value === $("#owner").value;
    }
    const helpers = candidates.filter((a) =>
      $$("#helpers input:enabled:checked").some((i) => i.value === a.id),
    );
    if (planned) {
      const main = nameOf($("#owner").value);
      const names = helpers.map((a) => a.name);
      $("#summary").textContent = (kind.value === "plan"
        ? main + " 先定义模块和接口，再补异常处理，交给 " + (names.join("、") || main) + " 核对用例。"
        : [main, ...names].join("、") + " 分别调研，由 " + main + " 汇总。") +
        "在群消息或「协作」里点「模拟完成」推进分工。";
      return;
    }
    const prep = assignments(g, $("#owner").value, m, [], helpers);
    $("#summary").textContent =
      (m === "manual" ? "由你调度。" : nameOf(g.lead) + " 统筹。") +
      (prep.length
        ? helpers.map((a) => a.name).join("、") + " 协作准备材料。"
        : "") +
      nameOf($("#owner").value) +
      " 提交，" +
      (m === "auto" ? "校验清单格式后自动交付。" : "最终版由你确认。");
  }
  if (mode === "host" && suggestedLayout(prefill)) {
    $("#kind").value = suggestedLayout(prefill);
  } else if (mode !== "auto" && /旅行横幅|夏日海报|旅行海报|夏日横幅/.test(prefill)) {
    $("#kind").value = "cover";
    if (/绿|松石/.test(prefill)) $(".toneOptions .green input").checked = true;
    else if (/橙|暖|夕阳|落日/.test(prefill))
      $(".toneOptions .warm input").checked = true;
  }
  for (const sel of ["#kind", "#newmode", "#owner", "#helpers"])
    $(sel).onchange = summary;
  summary();
}
function taskFromDraft() {
  const g = current();
  const text = drafts[g.id]?.trim() || "";
  const pointed = recipients(text, g);
  if (!pointed) return;
  if (g.mode === "manual" && pointed.length > 1) {
    const source = attachments[g.id];
    dialog(
      "分别派单",
      `<p>将为 ${esc(pointed.map(nameOf).join("、"))} 分别创建一项任务。</p>`,
      "确认派单",
      () => {
        for (const id of pointed)
          startTask({
            goal: text,
            title: nameOf(id) + " · " + text.slice(0, 26),
            mode: "manual", owner: id, source, fromDraft: true,
          });
      },
    );
    return;
  }
  newTask({ fromDraft: true, pointed });
}
function send() {
  const g = current(),
    text = $("#draft").value.trim(),
    file = attachments[g.id];
  if (!text && !file) return;
  const ctx = contextOf(g);
  if (text.startsWith("/") && !ctx.as && !ctx.taskId) {
    drafts[g.id] = text.replace(/^\/(task)?\s*/, "");
    $("#draft").value = drafts[g.id];
    taskFromDraft();
    return;
  }
  const people = recipients(text, g);
  if (!people) return;
  if (ctx.as || ctx.taskId || ctx.reply != null || people.length) {
    sendConversation(g, text, people);
    return;
  }
  if (text && g.mode === "host") {
    newTask({ fromDraft: true });
    return;
  }
  if (text && g.mode === "auto") {
    startTask({
      goal: text,
      title: Array.from(text).slice(0, 26).join(""),
      mode: "auto",
      owner: g.members.find((id) => id !== g.lead) || g.lead,
      source: file,
      fromDraft: true,
    });
    return;
  }
  post(g, "me", text || "分享了参考材料", {
    sent: true,
    file: file?.title,
  });
  if (g.mode === "collab" && text) {
    const team = g.members.slice(0, 3);
    const ideas = [
      "先确认面向谁、要交付什么，再决定第一版的范围。",
      "我建议先做两个对照方案，让差异一眼可见。",
      "定稿前把需要你确认的内容列成清单。",
    ];
    team.forEach((id, i) =>
      post(
        g,
        id,
        (i ? "@" + nameOf(team[i - 1]) + " " : "") +
          agent(id).role +
          "建议：" +
          ideas[i % ideas.length],
      ),
    );
  }
  emptyDraft(g);
  update(true);
  $("#draft").focus();
}
