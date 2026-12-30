function login() {
  app.innerHTML = `<main class="login"><section class="welcome">
 <div class="signBrand">${brand}<small>V2.1</small></div>
 <form id="login"><h1>登录工作台</h1><p>回到你的 Agent 工作群</p>
 <label class="field" for="user">用户名</label><input id="user" autocomplete="username" value="demo" required>
 <label class="field" for="pw">密码</label><div class="pass"><input id="pw" type="password" autocomplete="current-password" value="orbit" required>${btn("reveal", "eye", "显示密码")}</div>
 <div class="error" role="alert"></div><button class="primary">登录 ${icon("arrow-right")}</button>
 <p class="demo">演示账号　demo　 /　 密码　orbit</p></form>
 <small>静态体验版 · 仅模拟登录，请勿输入真实密码</small></section></main>`;
  $("#login").onsubmit = (e) => {
    e.preventDefault();
    if ($("#user").value.trim() !== "demo" || $("#pw").value !== "orbit") {
      $(".error").textContent = "用户名或密码错误，请使用下方演示账号。";
      return;
    }
    signed = true;
    side = innerWidth > 760;
    details = innerWidth > 1080;
    try {
      sessionStorage.orbitDemoV2 = "demo";
    } catch {}
    render(showLatestChat(current()));
    resumeRuns();
    if (!storage) toast("此浏览器仅在本页保留数据");
  };
}
function mosaic(g) {
  if (g.id === "potato-lab") return '<img src="./assets/potato.svg" alt="" width="40" height="40">';
  const list = g.members.map(agent);
  return list.length === 1
    ? bot(list[0].color, 40)
    : `<div class="mosaic">${list
        .slice(0, 4)
        .map((a) => bot(a.color, 17))
        .join("")}${list.length === 3 ? me(17) : ""}</div>`;
}
function groupRow(g) {
  const m = g.messages.at(-1);
  return `<button type="button" class="group ${!chosenInbox && !library && g === current() ? "active" : ""}" data-act="open:${g.id}">${mosaic(g)}<span class="grow"><span class="between"><b class="cut">${esc(g.name)}</b>${g.unread ? '<span class="unread"></span>' : ""}<time>${m?.time || ""}</time></span><span class="sub cut">${m ? esc((m.who === "me" ? "我" : agent(m.who).name) + "：" + m.text) : "开始群聊"}</span></span></button>`;
}
const memberRow = (a, lead = false) =>
  `<button type="button" class="member" data-act="agent:${a.id}">${bot(a.color, 34)}<span class="grow"><b class="cut">${esc(a.name)}</b><small class="cut">${esc(a.role)}</small></span>${lead ? '<span class="badge">主 Agent</span>' : ""}</button>`;
function libraryBody() {
  if (libraryTab === "providers") return providerPage();
  if (libraryTab === "mcp") return mcpPage();
  return `<section class="library">
    <div class="libraryTools">
      <label class="agentSearch">${icon("search",15)}<input id="filter" aria-label="筛选 Agent" value="${esc(rosterQuery)}" placeholder="搜索名称、职责或 Skill"></label>
      <select id="scopeFilter" aria-label="筛选配置范围">${[["all","全部范围"],["global","全局复用"],["project","有项目配置"]].map(([k,v])=>catalogOption(k,v,k===rosterScope)).join("")}</select>
      ${action("newagent","创建 Agent","plus","primary")}
    </div>
    <div class="rosterHead rosterLine"><span>成员 · ${db.agents.length}</span><span class="scopeCol">配置范围</span>
      <span class="model">默认模型</span><span class="skillCol">Skills</span><span class="groupCol">所在群聊</span><span></span></div>
    <div class="cards"></div>
  </section>`;
}
function cards() {
  const query = rosterQuery.trim().toLowerCase();
  $(".cards").innerHTML = db.agents.map(a=>{
    const global = profileFor(a,""), projects = a.profiles.filter(p=>p.root), p = global || projects[0];
    if ((rosterScope==="project" && !projects.length) || (rosterScope==="global" && !global)) return "";
    if (![a.name,a.role,...a.profiles.flatMap(q=>[q.root,...q.skills.map(s=>s.name)])].join(" ").toLowerCase().includes(query)) return "";
    const v=providerOf(p), groups=db.groups.filter(g=>g.members.includes(a.id));
    const scope=global ? "全局" : "项目专用";
    const enabled = a.profiles.flatMap(q=>q.skills.filter(s=>s.enabled)
      .map(s=>(q.root || "全局") + " · " + s.name));
    return `<button class="rosterLine" data-act="agent:${a.id}">
      <span class="row">${bot(a.color,36)}<span class="grow"><b class="cut">${esc(a.name)}</b><small class="cut" title="${executionLabel(a)}">${esc(a.role)} · ${behaviorLabels[a.execution.mode]}</small></span></span>
      <span class="scopeCol" title="${esc(projects.map(q=>q.root).join("\n"))}"><span class="configTag ${global?"shared":""}">${scope}</span>
        ${projects.length ? `<small class="cut">${global?"+ ":""}${projects.length} 个工程</small>` : ""}</span>
      <span class="model">${providerMark(v)}<span class="cut">${esc(modelOf(p).name)}<small class="cut">${esc(v.name)}</small></span></span>
      <span class="skillCol" title="${esc(enabled.join("\n"))}">${enabled.length ? icon("wand-sparkles",14) + enabled.length : "—"}</span>
      <span class="groupCol" title="${esc(groups.map(g=>g.name).join("、"))}">${groups.length} 个群聊</span>${icon("sliders-horizontal",15)}</button>`;
  }).join("") || empty("没有匹配的 Agent","search");
}
function bindLibrary() {
  if (libraryTab === "providers") return;
  if (libraryTab === "mcp") return bindMcp();
  cards();
  $("#filter").oninput = e => { rosterQuery=e.target.value; cards(); };
  $("#scopeFilter").onchange = e => { rosterScope=e.target.value; cards(); };
}
function closePicker() {
  picker = "";
  if ($(".popup")) $(".popup").hidden = true;
}
function mention(id) {
  const t = $("#draft"),
    left = t.value.slice(0, t.selectionStart),
    match = left.match(/[@＠][\p{L}\p{N}_-]*$/u);
  t.setRangeText(
    (!match && /[a-zA-Z0-9_.+-]$/.test(left) ? " " : "") + "@" + nameOf(id) + " ",
    match ? match.index : t.selectionStart,
    t.selectionEnd,
    "end",
  );
  t.focus();
  t.dispatchEvent(new Event("input"));
  closePicker();
}
function dialog(title, content, submit, handler) {
  closePicker();
  modal.className = "";
  delete modal.dataset.watch;
  modal.innerHTML = `<form><header class="between"><h2>${title}</h2>${btn("close", "x", "关闭")}</header>${content}
 <div class="error" role="alert"></div>${submit ? `<footer><button type="button" class="outline" data-act="close">取消</button><button class="primary">${submit}</button></footer>` : ""}</form>`;
  modal.querySelector("form").onsubmit = (e) => {
    e.preventDefault();
    const error = handler?.(new FormData(e.target));
    if (error && $("dialog .error")) $("dialog .error").textContent = error;
  };
  if (!modal.open) modal.showModal();
  modal.scrollTop = 0;
}
function closeDialog() {
  if (pendingGroup) {
    const tmp = pendingGroup;
    pendingGroup = null;
    groupForm(tmp);
    return;
  }
  modal.close();
}
const field = (label, id, val, placeholder, max = 40) =>
  `<label class="field" for="${id}">${label}</label><input id="${id}" name="${id}" value="${esc(val)}" placeholder="${placeholder}" maxlength="${max}" required>`;
function groupForm(g = { name: "", path: "", members: [], lead: "" }) {
  editingGroupId = g.id;
  const paths = [...new Set(db.groups.map((x) => x.path))];
  dialog(
    g.id ? "群聊设置" : "创建群聊",
    `
 ${field("群聊名称", "gname", g.name, "例如 旅行企划小组", 32)}
 <label class="field" for="path">工作区</label>
 <input id="path" name="path" list="paths" maxlength="220" required value="${esc(g.path)}" placeholder="选择已有路径或输入新路径">
 <datalist id="paths">${paths.map((p) => `<option value="${esc(p)}"></option>`).join("")}</datalist>
 <small>仅保存路径，不会创建或访问本地目录。</small>
 <div class="between" style="margin:12px 0 5px"><b>选择 Agent <small id="count"></small></b><button class="link" type="button" data-act="inline">${icon("plus", 15)}新建 Agent</button></div>
 <div class="checklist">${db.agents.map((a) => `<label class="member">${bot(a.color, 30)}<span class="grow cut">${esc(a.name)}　<small>${esc(a.role)}</small></span><small class="agentScope"></small><input type="checkbox" name="member" value="${a.id}" ${g.members.includes(a.id) ? "checked" : ""}></label>`).join("")}</div>
 <label class="field" for="lead">主 Agent</label><select name="lead" id="lead"></select>
 <small>主 Agent 负责新任务的分工，现有任务保留原调度者。</small>`,
    g.id ? "保存设置" : "创建群聊",
    (data) => {
      const name = data.get("gname").trim(),
        path = data.get("path").trim(),
        members = data.getAll("member"),
        lead = data.get("lead");
      if (!name || !path) return "请填写群聊名称和工作区路径";
      if (members.some(id => !profileFor(agent(id),path))) return "所选 Agent 不适用于此工程";
      if (!members.length || !members.includes(lead))
        return "至少选择一位 Agent 担任主 Agent";
      if (g.id) {
        const blocked = current().tasks.find(
          (t) =>
            live(t) &&
            (!members.includes(t.owner) ||
              t.steps?.some((s) => !s.done && !members.includes(s.by)) ||
              (petProject(t) && t.steps.some(s => !s.done) && petTeam.some(id => !members.includes(id))) ||
              (t.mode !== "manual" && !members.includes(t.lead))),
        );
        if (blocked)
          return (
            "此成员仍在处理「" +
            blocked.title +
            "」。请先接管、改派或结束该任务。"
          );
      }
      const info = { name, path, members, lead };
      if (g.id) {
        for (const m of openQuestions(current())) {
          if (!members.includes(m.who)) m.retired = true;
        }
        Object.assign(current(), info);
      }
      else {
        db.current = uid();
        db.groups.unshift({
          ...freshGroup(),
          ...info,
          id: db.current,
          messages: [],
          mode: "manual",
        });
      }
      modal.close();
      save();
      navigate(false, g.id ? tab : "chat");
      toast(g.id ? "群聊设置已更新" : "群聊已创建");
    },
  );
  function update() {
    for (const el of $$('.checklist input[name="member"]')) {
      const a = agent(el.value), p = profileFor(a,$("#path").value);
      el.disabled = !p;
      el.closest("label").querySelector(".agentScope").textContent = !p ? "仅限其他工程" : p.root ? "项目配置" : "全局";
    }
    const members = $$(".checklist input:checked:enabled").map(el => el.value);
    const lead = $("#lead").value || g.lead;
    $("#count").textContent = "已选 " + members.length;
    $("#lead").innerHTML =
      members
        .map(
          (id) =>
            `<option value="${id}" ${lead === id ? "selected" : ""}>${esc(agent(id).name)}</option>`,
        )
        .join("") || '<option value="">请先选择成员</option>';
  }
  $("#path").oninput = update;
  $(".checklist").onchange = update;
  update();
}
