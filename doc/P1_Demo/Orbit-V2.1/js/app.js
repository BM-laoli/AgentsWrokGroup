let roomListScroll = 0;
function render(bottom = false) {
  if (!signed) {
    login();
    return;
  }
  roomListScroll = $(".roomList .list")?.scrollTop ?? roomListScroll;
  const scroll = $(".stream")?.scrollTop || 0,
    paneScroll = $(".pane")?.scrollTop || 0,
    panelScroll = $(".details .list")?.scrollTop || 0;
  picker = "";
  const g = current(),
    inside = !library && !chosenInbox,
    shade =
      (side && innerWidth <= 760) || (inside && details && innerWidth <= 1080);
  const content = () =>
    ({
      chat,
      flow: collaborationView,
      memory: memoryView,
    })[tab](g);
  const count = g.tasks.filter(live).length;
  app.innerHTML = `<div class="shell">${desktopBar()}<div class="deskPanes">${shade ? '<div data-act="shade" class="shade"></div>' : ""}${sidebar(inside)}
 <main class="center" ${shade ? "inert" : ""}>
 <header class="bar"><div class="row roomName">${side ? "" : btn("side", "panel-left", "展开导航")}
 <h2 class="cut">${library ? "Agent 管理" : chosenInbox ? "待我确认" : esc(g.name)}</h2>${inside ? `<small class="memberCount">${g.members.length + 1} 位成员</small>` : ""}</div>

 ${
   inside
     ? `<nav class="tabs" aria-label="群聊页面">${Object.entries(tabs)
         .map(
           ([key, [title, symbol]]) =>
             `<button class="${key === tab ? "active" : ""}" data-act="tab:${key}" ${key === tab ? 'aria-current="page"' : ""}>${icon(symbol, 16)}${title}${key === "flow" && count ? "<small>" + count + "</small>" : ""}</button>`,
         )
         .join("")}</nav>`
     : library ? libraryTabs() : ""
 }
  <div class="row groupTools">${inside ? btn("editgroup", "settings-2", "群聊设置", "icon", 17) + btn("details", "panel-right", "团队动态", details ? "link" : "icon", 17) : ""}</div></header>
 ${library ? libraryBody() : chosenInbox ? inbox() : content()}</main>${inside ? panel(g) : ""}</div></div>`;
  if (inside) $(".roomList .list").scrollTop = roomListScroll;
  if ($(".details .list")) $(".details .list").scrollTop = panelScroll;
  if (library) return bindLibrary();
  if ($(".pane")) $(".pane").scrollTop = paneScroll;
  const selectCollaboration = $("#selectCollaboration");
  if (selectCollaboration) {
    selectCollaboration.onchange = (e) => {
      flowId = e.target.value;
      render();
      $("#selectCollaboration")?.focus({ preventScroll: true });
    };
    bindFlowGraph(g, selectedCollaboration(g));
  }
  if ($("#draft")) {
    composer();
    configureRoutes(g, bottom);
    const stream = $(".stream");
    stream.scrollTop = bottom ? stream.scrollHeight : scroll;
    // Keep the requesting member and @mention visible above the demo controls.
    if (bottom && g.messages.at(-1)?.toolRequest != null) {
      const message = stream.querySelector('[data-message="' + (g.messages.length-1) + '"]');
      if (message?.querySelector(".permitCard")) {
        const hidden = stream.getBoundingClientRect().top + 12 - message.getBoundingClientRect().top;
        if (hidden > 0) stream.scrollTop -= hidden;
      }
    }
  }
}
function search() {
  dialog(
    "搜索工作台",
    '<input id="query" placeholder="群名、路径、Agent 或任务" autofocus><div id="results"></div>',
  );
  function refresh() {
    const q = $("#query").value.trim().toLowerCase();
    const tasks = q
      ? db.groups
          .flatMap((g) =>
            g.tasks
              .filter((t) => (t.title + t.goal).toLowerCase().includes(q))
              .map((t) => taskRow(t, g.name, "checkin:" + g.id + ":" + t.id)),
          )
          .join("")
      : "";
    $("#results").innerHTML =
      db.groups
        .filter((g) => (g.name + g.path).toLowerCase().includes(q))
        .map(groupRow)
        .join("") +
        tasks +
        db.agents
          .filter((a) => (a.name + a.role).toLowerCase().includes(q))
          .map((a) => memberRow(a))
          .join("") || "<p>没有匹配的结果</p>";
  }
  $("#query").oninput = refresh;
  refresh();
}
function showHelp() {
  dialog(
    "Orbit V2.1 · 静态体验版",
    `<p class="reason">在「番茄土豆桌宠」批准 Atlas 的计划，再处理 Byte 的安装申请。点「模拟输出」，切换唤醒误差和联调报告。观察 Pico 和 Atlas 根据上游结果在群内派活。点判断消息下的分支标签可以定位到流程图。</p>\n <p class="reason">在「夏日漫游企划」点「回答 2 个问题」，可以从选项中挑选，也可以自己填写。提交后再审核新版。任务运行中可以暂停、改派和接管。在任务的版本记录里可以下载最终稿。</p>
 <p class="reason">在「Orbit 研发协作」中，点置顶栏的下拉箭头可以切换协作。点成员名字旁的状态，查看正在执行和排队的任务。点「模拟完成」可以推进一项分工。在主 Agent 托管模式下，打开「试试 @」，可以新建分步编写的 SDD 或并行调研。</p>
 <p class="reason">在「协作」里切换「面板」和「流程图」。点节点查输入和输出，点「分支」看验收条件。点条件标签只预览路径，审核操作在任务详情中确认。</p>
 <p class="reason">点发言人头像可引用回复。试试「@Mika 把背景改成落日橙」，或点击输入框旁的「试试 @」。系统会按消息和引用的任务判断。多项任务可能匹配时，请选择目标。需要纠正时可点「撤销」或「改为新任务」。想体验 Agent 互相点名或找你确认，可以从团队动态打开成员详情，选择「模拟 TA 在群里发言」。</p>
 <p class="reason">登录、模型和执行过程均为模拟。仅在此浏览器保存数据，不访问工作区、不上传文件。请勿输入真实密码和敏感材料。</p>
 <div class="control">${action("replay", "复制一份初始示例", "rotate-ccw")}${action("multiDemo", "在新群体验多任务选择", "plus","primary")}</div>`,
  );
}
function dispatch(act) {
  const [key, id, arg] = act.split(":");
  if (key === "reveal") {
    const t = $("#pw");
    t.type = t.type === "password" ? "text" : "password";
    $(".pass button").outerHTML = btn(
      "reveal",
      t.type === "text" ? "eye-off" : "eye",
      t.type === "text" ? "隐藏密码" : "显示密码",
    );
    return;
  }
  if (!signed) return;
  const g = current();
  switch (key) {
    case "logout":
      dialog(
        "退出登录",
        "<p>当前浏览器内保存的群聊和 Agent 配置将保留。</p>",
        "退出登录",
        () => {
          try {
            sessionStorage.removeItem("orbitDemoV2");
          } catch {}
          signed = false;
          library = false;
          chosenInbox = false;
          tab = "chat";
          drafts = {};
          attachments = {};
          conversations = {};
          collaborationMode = "board";
          jobFilter = "all";
          expandedPin = false;
          expandedAgent = "";
          modal.close();
          for (const timer of runTimers.values()) clearTimeout(timer);
          runTimers.clear();
          render();
        },
      );
      break;
    case "close":
      closeDialog();
      break;
    case "help":
      showHelp();
      break;
    case "examples":
      $("#draft").focus();
      if (picker === "examples") closePicker();
      else showPicker("examples");
      break;
    case "example":
      fillExample(g, tryMessages(g)[id]);
      break;
    case "multiDemo":
      modal.close();
      multiTaskDemo();
      break;
    case "confirmRoute":
      confirmRoute(g, id);
      break;
    case "undoIntent":
    case "convertIntent":
      undoChange(g, g.messages[id], key === "convertIntent");
      break;
    case "createIntent": {
      const m = g.messages[id];
      const origin = m.offer, source = g.messages[origin];
      if (!source || source.created) return;
      createFromChat(g, { origin, people: [m.who], body: withoutTags(source.text, g) });
      break;
    }
    case "replay": {
      const copy = copyDemoGroup();
      copy.name += " · 副本";
      db.groups.unshift(copy);
      chooseGroup(copy);
      break;
    }
    case "search":
      search();
      break;
    case "home":
      navigate(false);
      break;
    case "open":
      chooseGroup(db.groups.find((x) => x.id === id));
      break;
    case "library":
      libraryTab = "agents";
      navigate(true);
      break;
    case "libraryTab":
      libraryTab = id;
      render();
      break;
    case "addMcp":
    case "editMcp":
      mcpForm(db.mcpServers.find(s=>s.id===id));
      break;
    case "removeMcp":
      removeMcp(db.mcpServers.find(s=>s.id===id));
      break;
    case "mcpMembers":
      mcpMembers(db.mcpServers.find(s=>s.id===id));
      break;
    case "agentMcp":
      agentForm(id,"mcp");
      break;
    case "vendor":
      vendorId = id;
      render();
      break;
    case "newVendor":
      vendorForm();
      break;
    case "editVendor":
      vendorForm(selectedVendor());
      break;
    case "addLLM":
    case "editLLM":
      llmForm(id);
      break;
    case "removeVendor":
    case "removeLLM":
      removeCatalogEntry(id);
      break;
    case "inbox":
      library = false;
      chosenInbox = true;
      if (innerWidth <= 760) side = false;
      render();
      break;
    case "checkin":
      flowId = arg;
      if (["planning","permission"].includes(taskPhase(taskOf(arg,db.groups.find(x=>x.id===id))))) {
        chooseGroup(db.groups.find(x=>x.id===id));
        showTask(taskOf(arg));
        break;
      }
      chooseGroup(
        db.groups.find((x) => x.id === id),
        "flow",
      );
      $("#card-" + arg)?.scrollIntoView({ block: "start" });
      showTask(taskOf(arg));
      break;
    case "tab":
      navigate(false, id);
      if ($(".pane")) $(".pane").scrollTop = 0;
      break;
    case "side":
      side = !side;
      if (innerWidth <= 1080) details = false;
      render();
      break;
    case "details":
      details = !details;
      if (innerWidth <= 760) side = false;
      render();
      break;
    case "shade":
      if (innerWidth <= 760) side = false;
      details = false;
      render();
      break;
    case "newgroup":
      groupForm();
      break;
    case "editgroup":
      groupForm(g);
      break;
    case "execution":
      agentForm(id,"execution");
      break;
    case "agent":
      agentForm(id);
      break;
    case "newagent":
      agentForm();
      break;
    case "inline":
      pendingGroup = {
        id: editingGroupId,
        name: $("#gname").value,
        path: $("#path").value,
        members: $$(".checklist :checked").map((b) => b.value),
        lead: $("#lead").value,
      };
      agentForm();
      break;
    case "person":
      memberDetails(id);
      break;
    case "direct":
      newTask({ who: id });
      break;
    case "pick":
    case "mode":
      $("#draft").focus();
      picker === key ? closePicker() : showPicker(key);
      break;
    case "join": {
      const tasks = g.tasks.filter(live);
      $("#draft").focus();
      if (picker === "intervention") closePicker();
      else if (tasks.length === 1) openChat(g, { taskId: tasks[0].id });
      else showPicker("intervention");
      break;
    }
    case "simulate":
      openChat(g, { as: id });
      break;
    case "intervene":
      expandedPin = false;
      flowId = id;
      openChat(g, { taskId: id }, arg);
      break;
    case "talk":
      openChat(g, arg ? { taskId: arg } : null, id);
      break;
    case "replyTo": {
      const group = db.groups.find((x) => x.id === id);
      replyInChat(group, group.messages.findIndex((m) => m.request === arg));
      break;
    }
    case "mention":
      mention(id);
      break;
    case "setmode":
      g.mode = id;
      update();
      $("#draft").focus();
      toast("后续消息使用" + tabLabel(id));
      break;
    case "send":
      send();
      break;
    case "attach":
      $("#file").click();
      break;
    case "remove":
      delete attachments[g.id];
      render();
      break;
    case "slash":
      drafts[g.id] = "";
      $("#draft").value = "";
      newTask({ fromDraft: true });
      break;
    case "newtask":
      if (tab === "chat") taskFromDraft();
      else newTask();
      break;
    case "acceptPlan":
      acceptPlan(g,taskOf(id),Number(arg));
      break;
    case "editPlan":
      editPlan(g,taskOf(id),Number(arg));
      break;
    case "allowOnce":
    case "allowTask":
    case "denyTool":
    case "retryTool":
      answerTool(g,taskOf(id),Number(arg),key);
      break;
    case "petGraph":
      flowId = id;
      collaborationMode = "graph";
      petFocus = arg;
      navigate(false, "flow");
      break;
    case "petRestart":
      petRestart(g);
      break;
    case "collabMode":
      if (collaborationMode === id) break;
      collaborationMode = id;
      render();
      $(".collabSpace").scrollTop = 0;
      $('.viewSwitch [aria-pressed="true"]')?.focus({ preventScroll: true });
      break;
    case "jobFilter":
      jobFilter = id;
      render();
      $(".collabSpace").scrollTop = 0;
      $('.phaseFilter[aria-pressed="true"]')?.focus({ preventScroll: true });
      break;
    case "activity":
      expandedAgent = expandedAgent === id ? "" : id;
      render();
      $('[data-act="activity:' + id + '"]')?.focus({ preventScroll: true });
      if (expandedAgent) $("#work-" + id)?.scrollIntoView({ block: "nearest" });
      break;
    case "expandPin":
      expandedPin = !expandedPin;
      render();
      $(".jumpChat")?.focus({ preventScroll: true });
      break;
    case "material":
      addMaterial();
      break;
    case "addnote":
      saveMemory();
      break;
    case "remember":
      saveMemory(null, g.messages[id].text);
      break;
    case "editnote":
      saveMemory(g.notes.find((n) => n.id === id));
      break;
    case "delnote":
      dialog(
        "删除这条记忆？",
        "<p>已经生成的稿件不会受到影响。</p>",
        "确认删除",
        () => {
          g.notes = g.notes.filter((n) => n.id !== id);
          modal.close();
          update();
        },
      );
      break;
    case "reply":
      replyInChat(g, Number(id));
      break;
    case "unquote":
      resetContext(g);
      render();
      $("#draft").focus();
      break;
    case "convert":
      newTask({ text: g.messages[id].text, pointed: mentionedAgents(g.messages[id].text, g) });
      break;
    default:
      taskAction(key, taskOf(id), Number(arg));
  }
}
document.addEventListener("click", (e) => {
  const el = e.target.closest("[data-act]");
  if (el) dispatch(el.dataset.act);
  else if (!e.target.closest(".popup")) closePicker();
});
$("#file").onchange = async (e) => {
  const file = e.target.files[0];
  if (!file) return;
  const groupId = db.current;
  e.target.value = "";
  if (file.size > 65536 || !/[.](md|txt|csv|json)$/i.test(file.name)) {
    toast("请选择 64 KB 以内的 Markdown、TXT、CSV 或 JSON 文本");
    return;
  }
  try {
    const text = await file.text();
    if (!signed) return;
    attachments[groupId] = { id: uid(), title: file.name, text };
    render();
    toast("已在本地读取，发送后可在新任务中引用");
  } catch {
    toast("无法读取，请重新选择文件");
  }
};
modal.oncancel = (e) => {
  e.preventDefault();
  closeDialog();
};
document.addEventListener("keydown", (e) => {
  if (!signed || modal.open) return;
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
    e.preventDefault();
    search();
  }
  if (e.key === "Escape") {
    if (picker) closePicker();
    else if ($(".shade")) dispatch("shade");
    else if (expandedPin) dispatch("expandPin");
    else if (expandedAgent && $("#draft")) dispatch("activity:" + expandedAgent);
  }
});
for (const size of [760, 1080])
  matchMedia("(max-width:" + size + "px)").addEventListener("change", () => {
    side = innerWidth > 760;
    details = innerWidth > 1080;
    if (signed) render();
  });
render(signed && showLatestChat(current()));
if (signed) resumeRuns();
