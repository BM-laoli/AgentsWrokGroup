function download(name, text, url) {
  const a = document.createElement("a");
  a.href =
    url ||
    URL.createObjectURL(new Blob([text], { type: "text/plain;charset=utf-8" }));
  a.download = name.replace(/[\\/:*?"<>|]/g, "-");
  document.body.append(a);
  a.click();
  a.remove();
  if (!url) setTimeout(() => URL.revokeObjectURL(a.href), 60000);
}
function downloadVersion(t, n) {
  const v = t.versions[n - 1];
  download(fileName(t, n), v.text, v.tone ? coverURL(v) : null);
}
function showMaterial(p) {
  if (!p) return;
  dialog(
    "查看文件",
    `<h3 class="cut">${esc(p.title)}</h3><pre class="document">${esc(p.text)}</pre><div class="control">${action("savefile", "下载", "download", "primary")}</div>`,
  );
  $("[data-act=savefile]").onclick = () => download(p.title, p.text);
}
const folderBtn = (g) =>
  `<button class="workspace" data-act="editgroup">${icon("folder", 19)}<span class="grow cut" title="${esc(g.path)}">${esc(g.path)}</span>${icon("square-pen", 15)}</button>`;
function addMaterial() {
  dialog(
    "添加文本材料",
    field("文件名", "filename", "", "例如 产品简报.md", 68) +
      `<label class="field" for="material">材料内容</label><textarea rows="7" required maxlength="8000" name="material" id="material"></textarea><small>材料仅存在当前浏览器中。新建任务时可手动引用。</small>`,
    "添加",
    (data) => {
      const title = data.get("filename").trim(),
        text = data.get("material").trim();
      if (!title || !text) return "请填写文件名和内容";
      current().sources.unshift({ title, text, id: uid() });
      modal.close();
      update();
    },
  );
}
function memoryView(g) {
  return withPage(
    panelTitle(
      "群记忆",
      "仅在本群内使用。允许读取群记忆的 Agent 会在下次执行时引用。",
      action("addnote", "添加记忆", "plus", "primary"),
    ) +
      (g.notes.length
        ? g.notes
            .map(
              (
                n,
              ) => `<div class="memo"><div class="between"><span class="row">${icon("book-marked", 15)}${esc(n.by)}</span><div>
 ${btn("editnote:" + n.id, "pencil", "编辑记忆", "icon", 15)}${btn("delnote:" + n.id, "trash-2", "删除记忆", "icon", 15)}</div></div><p>${esc(n.body)}</p></div>`,
            )
            .join("")
        : empty(
            "将关键决定和团队约定存到这里，也可以从群消息保存。",
            "book-marked",
          )),
  );
}
function saveMemory(n, text) {
  dialog(
    n ? "编辑记忆" : "添加群记忆",
    `<label class="field" for="note">团队约定</label><textarea id="note" name="note" rows="6" required maxlength="1500" placeholder="例如，所有交付前都要核对来源…">${esc(n?.body || text || "")}</textarea><small>保存后仅影响新的执行，已生成的版本保持原样。</small>`,
    "保存",
    (data) => {
      const body = data.get("note").trim();
      if (!body) return "请填写记忆";
      if (n) n.body = body;
      else current().notes.unshift({ id: uid(), body, by: "林一" });
      modal.close();
      update();
      toast("已保存到群记忆");
    },
  );
}
function memberWork(g, a) {
  const jobs = assignmentsFor(g, a.id);
  const leading = g.tasks.filter(
      (t) => t.lead === a.id && t.mode !== "manual" && live(t),
    ),
    prep = g.tasks.flatMap(t => workOf(t).reverse()).find((x) => x.by === a.id && x.state === "done");
  if (jobs.length) {
    const { name, state } = jobs[0];
    if (state==="permission" || state==="blocked") return [state,requestFor(jobs[0].t).title,phases[state]];
    const queued = jobs.filter((j) => j.state === "queued").length;
    const running = jobs.filter((j) => j.state === "running").length;
    const more = queued && state !== "queued" ? " · 排队 " + queued : "";
    return [state, name, running > 1 ? running + " 项进行中" : workLabel(state), more];
  }
  if (leading.some((t) => t.steps && t.state === "running"))
    return ["idle", "协调成员分工", "统筹中"];
  if (leading.length)
    return [
      "idle",
      leading[0].state === "planning" ? "等待你批准计划" : leading[0].state === "asking"
        ? "等待你回答"
        : leading[0].state === "review"
          ? "等待你确认定稿"
          : "等待前序成果",
      "等待中",
    ];
  if (prep) return ["done", prep.name, "已完成"];
  if (
    g.tasks.some(
      (t) => t.state === "done" && (t.owner === a.id || t.lead === a.id),
    )
  )
    return ["done", a.role, "已完成"];
  return ["idle", a.role, "空闲"];
}
function memberDetails(id) {
  const g = current(),
    a = agent(id),
    work = memberWork(g, a),
    profile = profileFor(a, g.path);
  const jobs = g.tasks.filter((t) =>
    involves(t, id) || t.lead === id,
  );
  dialog(
    "成员详情",
    `<div class="row">${bot(a.color, 48)}<div class="grow"><h3>${esc(a.name)}</h3><small>${esc(a.role)}</small></div><span class="pill ${work[0]}">${work[2]}</span></div>
 <p class="reason">${esc(profile?.prompt || a.prompt)}</p>
 ${configSummary(a,g.path)}
 <div class="between caption">本群任务 ${jobs.length}</div>${jobs.map((t) => taskRow(t)).join("") || "<small>还没有参与任务</small>"}
 <div class="control">${action("agent:" + id, "编辑设置", "sliders-horizontal")}${action("direct:" + id, "给 TA 派单", "plus")}${action("talk:" + id, "在群里提及", "at-sign", "primary")}</div>
 <div class="simulateRow">${action("simulate:" + id, "模拟 TA 在群里发言", "message-circle", "textBtn")}</div>`,
  );
}
function panel(g) {
  const items = [g.lead, ...g.members.filter((id) => id !== g.lead)].map(agent);
  const pendingTasks = g.tasks.filter(needsUser);
  const questions = openQuestions(g);
  return `<aside class="details" ${details ? "" : "hidden"}><div class="bar"><h3>团队动态</h3>${btn("details", "x", "收起团队动态")}</div>
 <div class="list">
 <div class="between caption first"><span>群成员 · ${items.length + 1}</span>${btn("editgroup", "user-plus", "管理群成员", "icon", 16)}</div>
 ${items
   .map((a) => {
     const [state, desc, label, more] = memberWork(g, a);
     return `<button class="member" data-act="person:${a.id}">${bot(a.color, 35)}<div class="grow"><span class="between"><b class="cut">${esc(a.name)} ${a.id === g.lead ? '<span class="badge">主 Agent</span>' : ""}</b><span class="pill ${state}">${label}</span></span><small class="cut">${esc(desc)}${more || ""}</small></div></button>`;
   })
   .join("")}
 <div class="member">${me(35)}<b>林一 <small>（我）</small></b><small class="push">群主</small></div>
 ${pendingTasks.length || questions.length ? `<div class="divider"></div><div class="caption">需要你确认</div>${questions.map((m) => `<button class="waiting" data-act="replyTo:${g.id}:${m.request}"><div class="grow"><b class="cut">${esc(m.text)}</b><small class="cut">${esc(nameOf(m.who))} · 等你回复</small></div>${icon("undo-2", 15)}</button>`).join("")}${pendingTasks.map((t) => `<button class="waiting" data-act="task:${t.id}"><div class="grow"><b class="cut">${esc(t.title)}</b><small class="cut">${esc(nameOf(pendingActor(t)))} · ${esc(pendingDescription(t))}</small></div>${icon("chevron-right", 15)}</button>`).join("")}` : ""}
 <div class="divider"></div><div class="between caption">工作区${action("material", "添加材料", "plus", "textBtn")}</div>
 ${folderBtn(g)}
 </div></aside>`;
}
