function progress(t) {
  const jobs = workOf(t), total = jobs.length;
  const done = jobs.filter((j) => j.state === "done").length;
  const unit = t.layout === "plan" ? "步" : "项";
  return `<div class="meter"><span class="track" role="progressbar" aria-label="已完成分工" aria-valuemin="0" aria-valuenow="${done}" aria-valuemax="${total}"><i style="width:${(done / total) * 100}%"></i></span><small>${done} / ${total} ${unit}</small></div>`;
}
function pinRow(g, t, selected) {
  const jobs = workOf(t);
  const posts = g.messages.filter((m) => m.collaboration && m.topic === t.id);
  const active = jobs.filter((j) => j.state === "running");
  const queued = jobs.filter((j) => j.state === "queued");
  const people = [...new Set(jobs.map((j) => j.by))];
  return `<section class="pinRow ${selected ? "selected" : ""}">
    <div class="pinHeading">
      <button class="pickPin" data-act="pin:${t.id}" aria-pressed="${selected}" title="切换置顶任务">
        ${icon(selected ? "circle-check" : "circle-dot", 15)}<b class="cut">${esc(t.title)}</b></button>
      ${badge(taskPhase(t))}${progress(t)}
    </div>
    <div class="pinMembers">${people.map((id) => {
      const assignments = jobs.filter((j) => j.by === id);
      const job = assignments.find((j) => j.state !== "done") || assignments.at(-1);
      const more = assignments.filter((j) => j.state === "queued" && j !== job);
      return `<button data-act="task:${t.id}" class="pinPerson">${bot(agent(id).color, 21)}
        <b>${esc(nameOf(id))}</b>${workStatus(job.state)}<span class="cut">${esc(job.name)}</span>
        ${more.length ? "<small>排队 " + more.length + "</small>" : ""}</button>`;
    }).join("")}</div>
    <div class="pinActions"><small>${workType(t)}${active.length ? " · 执行 " + active.length : ""}${queued.length ? " · 排队 " + queued.length : ""}</small>
      ${action("jumpChat:" + t.id, posts.length ? posts.length + " 条消息" : "群内消息", "messages-square", "textBtn")}
      ${action("flow:" + t.id, "看分工", "arrow-up-right", "textBtn")}</div>
  </section>`;
}
function pinnedWork(g) {
  const tasks = g.tasks.filter(live);
  if (!tasks.length) return "";
  const t = tasks.find((x) => x.id === flowId) || tasks[0];
  const participants = [...new Set(tasks.flatMap(workOf).map((j) => j.by))];
  const toggle = `<button type="button" class="jumpChat" data-act="expandPin" aria-controls="pinList" aria-expanded="${expandedPin}" title="展开或收起本群分工">
    <span class="stack">${participants.slice(0, 3).map((id) => bot(agent(id).color, 21)).join("")}</span>
    ${tasks.length > 1 ? tasks.length + " 项协作" : participants.length > 1 ? participants.length + " 人分工" : "分工详情"}${icon("chevron-down", 14)}</button>`;
  return `<section class="pinnedWork" aria-label="置顶任务">
    <div class="workStrip">
      <button class="workTitle" data-act="task:${t.id}" title="查看任务详情 · ${esc(t.title)}">
        ${icon("list-checks", 17)}<b class="cut">${esc(t.title)}</b>${badge(taskPhase(t))}
      </button>
      ${progress(t)}
      <div class="workTools">${toggle}${action((petProject(t) ? "petGraph:" : "flow:") + t.id, petProject(t) ? "流程图" : "查看协作", "git-branch", "textBtn")}${interveneButton(t)}</div>
    </div>
    <div id="pinList" ${expandedPin ? "" : "hidden"}>${expandedPin ? tasks.map((x) => pinRow(g, x, x === t)).join("") : ""}</div>
  </section>`;
}
function jumpToCollaboration(g, t) {
  expandedPin = false;
  flowId = t.id;
  if (tab !== "chat") navigate(false, "chat");
  else render();
  let index = g.messages.findIndex((m) => m.topic === t.id && m.collaboration);
  if (index < 0) index = g.messages.findIndex((m) => relatedTask(m) === t.id);
  const row = $(`.stream [data-message="${index}"]`);
  if (!row) return toast("这项任务还没有群内消息");
  row.scrollIntoView({ block: "start" });
  row.querySelector(".senderAvatar")?.focus({ preventScroll: true });
  if (!matchMedia("(prefers-reduced-motion: reduce)").matches)
    row.animate([{ backgroundColor: "#eeeefe" }, { backgroundColor: "transparent" }], 1200);
}
function revisionView(t, v, compact = false) {
  return v.tone
    ? `<img class="cover" src="${coverURL(v)}" alt="${esc(v.heading)} · ${toneNames[v.tone]}">`
    : `<pre class="document ${compact ? "short" : ""}">${esc(v.text)}</pre>`;
}
function decisionButtons(t) {
  if (t.state === "asking")
    return action("task:" + t.id, "回答 2 个问题", "message-circle", "primary");
  if (t.state === "paused") return action("resume:" + t.id, "继续执行", "play");
  if (t.state !== "review") return "";
  return (
    action("revise:" + t.id, "退回修改", "undo-2") +
    action(
      "approve:" + t.id + ":" + t.versions.length,
      "通过并交付",
      "check",
      "primary",
    )
  );
}
function resultCard(t, n) {
  const v = t.versions[n - 1],
    fresh = n === t.versions.length,
    isReview = fresh && (needsUser(t) || t.state === "paused");
  return `<div class="result">
 <button type="button" class="artButton" data-act="version:${t.id}:${n}" aria-label="预览第 ${n} 版">${revisionView(t, v, true)}<span>${icon("expand", 15)}</span></button>
 <div class="between artifactfoot"><button type="button" class="filename" data-act="version:${t.id}:${n}">${icon(v.tone ? "image" : "file-text", 16)}<span class="cut">${esc(fileName(t, n))}</span></button>
 <div class="row">${v.response ? "<small>已回答</small>" : v.rejected ? "<small>已退回</small>" : v.approved ? '<span class="done status">已通过</span>' : !fresh ? "<small>已过期</small>" : t.state === "cancelled" ? "<small>已取消</small>" : ""}
 ${isReview ? decisionButtons(t) : action("task:" + t.id, "查看任务", "chevron-right", "textBtn")}</div></div></div>`;
}
function taskRow(t, subtitle = "", cmd = "task:" + t.id) {
  return `<button type="button" data-act="${cmd}" class="taskrow">${bot(agent(pendingActor(t)).color, 37)}<div class="grow"><b class="cut">${esc(t.title)}</b>
 <small class="cut">${esc(subtitle || assignee(t) + " · " + heading(t) + "　/　调度者 " + ownerName(t))}</small></div>${badge(taskPhase(t))}${icon("chevron-right", 16)}</button>`;
}
function inbox() {
  const list = pending();
  return withPage(
    `<div class="inboxSummary">待处理 <span>${list.length}</span></div>` +
      (list.length
        ? list
            .map(({ g, t, m }) => m
              ? `<button class="taskrow" data-act="replyTo:${g.id}:${m.request}">${bot(agent(m.who).color, 37)}
                <div class="grow"><b class="cut">${esc(m.text)}</b><small class="cut">${esc(g.name)} · ${esc(nameOf(m.who))}</small></div>
                <span class="status asking">待回复</span></button>`
              : taskRow(
                t,
                g.name + "　/　" + nameOf(pendingActor(t)) + " · " + pendingDescription(t),
                "checkin:" + g.id + ":" + t.id,
              ),
            )
            .join("")
        : empty(
            "已全部处理",
            "circle-check",
            action("home", "返回群聊", "arrow-left"),
          )),
  );
}
function historyView(t) {
  return `<div class="history">${[...t.history]
    .reverse()
    .map(
      ([time, line]) =>
        `<div><time>${esc(time)}</time><span>${esc(line)}</span></div>`,
    )
    .join("")}</div>`;
}
function taskControls(t) {
  if (!live(t))
    return last(t)
      ? action(
          "version:" + t.id + ":" + t.versions.length,
          "查看最后一版",
          "files",
        )
      : "";
  const id = t.id;
  if (t.state==="planning") return action("stop:"+id,"取消任务","","danger");
  return [
    interveneButton(t),
    t.state === "running" && !t.steps?.some((s) => !s.done)
      ? action("finish:" + id, "模拟完成", "chevrons-right", "primary")
      : "",
    t.state === "paused"
      ? action("resume:" + id, "继续执行", "play", "primary")
      : t.state === "running"
        ? action("pause:" + id, "暂停", "pause")
        : "",
    !needsUser(t) ? action("revise:" + id, t.steps ? "更换汇总人" : "调整分工", "pencil") : "",
    t.mode === "manual"
      ? action("return:" + id, "交还托管", "sparkles")
      : action("take:" + id, "接管任务", "hand"),
    t.state === "paused" ? "" : decisionButtons(t),
    action("stop:" + id, "取消任务", "", "danger"),
  ].join("");
}
function showTask(t) {
  if (t.state === "asking") return showQuestions(t);
  if (t.state==="planning") {
    dialog("确认计划", planCard(t,t.proposal.revision,true) + '<div class="control">'+taskControls(t)+'</div>');
    return;
  }
  const v = last(t);
  dialog(
    "任务详情",
    `<div class="between"><h3 class="cut">${esc(t.title)}</h3>${badge(taskPhase(t))}</div>
 ${["permission","blocked"].includes(taskPhase(t)) ? permissionCard(t,t.requests.length-1) : ""}
 <p class="reason">${esc(t.goal)}</p>
 <div class="meta">调度者　${esc(ownerName(t))}　 ·　 ${t.steps ? "汇总人" : "执行者"}　${esc(assignee(t))}</div>
 ${progress(t)}
 ${t.steps ? workBoard(t) : ""}
 <div class="control">${taskControls(t)}</div>
 ${t.state === "review" ? "<small>退回修改时可以改派给其他成员，已完成的材料会保留。</small>" : ""}
 ${
   v
     ? `<div class="between caption">版本记录${t.versions.length > 1 ? action("compare:" + t.id, "对比最近两版", "arrow-right-left", "link") : ""}</div>
 ${t.versions
   .map(
     (r, i) =>
       `<button type="button" class="member" data-act="version:${t.id}:${i + 1}">${r.tone ? `<img class="thumb" alt="" src="${coverURL(r)}">` : icon("file-text")}<div class="grow"><b>v${i + 1} · ${esc(nameOf(r.by))}</b><small class="cut">${esc(r.rejected || r.note || "首次提交")}</small></div><small>${r.response ? "已回答" : r.rejected ? "已退回" : r.approved ? "已通过" : r === v ? phases[t.state] : "已过期"}</small>${icon("chevron-right", 14)}</button>`,
   )
   .reverse()
   .join("")}`
     : ""
 }
 ${t.temporary?.length ? '<p class="reason">临时协作　' + t.temporary.map((a) => esc(a.name + "（" + a.role + "）")).join("、") + "</p>" : ""}
 <details class="fold"><summary>${t.steps ? "输入材料" : "分工与输入材料"}</summary>${t.steps ? "" : workBoard(t)}<p class="reason">${esc([t.source, ...t.memory].filter(Boolean).join("\n") || "使用任务目标")}</p></details>
 <details class="fold"><summary>操作记录 · ${t.history.length}</summary>${historyView(t)}</details>`,
  );
  modal.dataset.watch = t.id;
}
function showVersion(t, n) {
  const v = t.versions[n - 1];
  dialog(
    "查看成果 · v" + n,
    `<h3 class="cut">${esc(t.title)}</h3><p class="reason">${esc(nameOf(v.by))}　·　${esc(v.time)}${v.approved ? "　·　已通过" : v.rejected ? "　·　已退回" : ""}</p>${revisionView(t, v)}
 ${v.note ? '<p class="reason">本版要求　' + esc(v.note) + "</p>" : ""}${v.rejected ? '<p class="reason">退回原因　' + esc(v.rejected) + "</p>" : ""}
 <div class="control">${action("task:" + t.id, "任务详情", "arrow-left")}${action("download:" + t.id + ":" + n, "下载", "download")}
 ${t.versions.length > 1 ? action("compare:" + t.id, "版本对比", "arrow-right-left") : ""}
 ${n === t.versions.length ? decisionButtons(t) : "<small>历史版本不可审批</small>"}</div>`,
  );
  modal.classList.add("wide");
}
function compare(t) {
  dialog(
    "版本对比",
    `<div class="compare">${t.versions
      .slice(-2)
      .map(
        (
          v,
          i,
        ) => `<div><h3>v${t.versions.length - 1 + i} · ${esc(nameOf(v.by))}</h3>${revisionView(t, v)}
 <p class="reason">${v.tone ? toneNames[v.tone] + " · " + esc(v.heading) : ""}</p>
 <small>${v.rejected ? "退回原因　" + esc(v.rejected) : v.note ? "本版要求　" + esc(v.note) : "初稿"}</small></div>`,
      )
      .join(
        "",
      )}</div><div class="control">${action("task:" + t.id, "任务详情", "arrow-left")}${decisionButtons(t)}</div>`,
  );
  modal.classList.add("compareWide");
}
function personSelect(g, who, label = "执行者") {
  return `<label class="field" for="owner">${label}</label><select id="owner" name="owner">${g.members
    .map(agent)
    .map(
      (a) =>
        `<option value="${a.id}" ${a.id === who ? "selected" : ""}>${esc(a.name + " · " + a.role)}</option>`,
    )
    .join("")}</select>`;
}
function toneFields(t) {
  const orig = t.tone || last(t)?.tone || "blue";
  return `<div class="row toneOptions">${Object.entries(toneNames)
    .map(
      ([tone, label]) =>
        `<label class="${tone}"><input type="radio" name="tone" value="${tone}" ${tone === orig ? "checked" : ""}>${label}</label>`,
    )
    .join(
      "",
    )}</div>${field("画面标题", "heading", t.heading || last(t)?.heading || "夏日漫游", "海报标题", 12)}`;
}
function revise(t) {
  const key = pendingId(t),
    review = t.state === "review";
  dialog(
    review ? "退回修改" : "调整分工",
    `<h3 class="cut">${esc(t.title)}</h3>
 ${personSelect(current(), t.owner, "改派或保留执行者")}
 ${t.kind === "cover" ? toneFields(t) + "<small>示例图会按所选配色和标题更新。</small>" : ""}
 <label class="field" for="feedback">修改意见</label><textarea id="feedback" name="feedback" maxlength="600" required rows="3" placeholder="写下希望改进的地方…">${esc(t.feedback?.at(-1)?.slice(0, 600))}</textarea>
 <small>原执行将停止。修订后由你重新审核，前序材料不重复生成。</small>`,
    review ? "退回并重新执行" : "重新执行",
    (data) => {
      if (!guard(t, key)) return;
      const note = data.get("feedback").trim();
      if (!note) return "请填写修改意见";
      const heading = data.get("heading")?.trim();
      if (t.kind === "cover" && !heading) return "请填写画面标题";
      if (review) last(t).rejected = note;
      t.owner = data.get("owner");
      t.edit = note;
      if (t.kind === "cover") {
        t.heading = heading;
        t.tone = data.get("tone");
      }
      if (t.mode === "auto") t.mode = "host";
      noteEvent(t, "林一 交给 " + assignee(t) + " 修改：" + note);
      const prefix = "@" + assignee(t) + " ";
      post(current(), "me", note.startsWith(prefix) ? note : prefix + note, {
        ref: t.id,
        sent: true,
      });
      queue(current(), t);
      modal.close();
      update(true);
      showTask(t);
    },
  );
}
function taskAction(key, t, n) {
  const g = current();
  if (!t) return;
  if (key === "task") {
    showTask(t);
    return;
  }
  if (key === "version") {
    showVersion(t, n);
    return;
  }
  if (key === "download") {
    downloadVersion(t, n);
    return;
  }
  if (key === "compare") {
    compare(t);
    return;
  }
  if (key === "prep") {
    showMaterial(t.prep[n]);
    return;
  }
  if (key === "pin") {
    flowId = t.id;
    expandedPin = false;
    render();
    $(".jumpChat")?.focus();
    return;
  }
  if (key === "advance") return advanceStep(g, t, n);
  if (key === "flow") {
    flowId = t.id;
    navigate(false, "flow");
    $("#card-" + t.id)?.scrollIntoView({ block: "start" });
    return;
  }
  if (key === "jumpChat") {
    jumpToCollaboration(g, t);
    return;
  }
  if (!live(t)) return;
  if (t.state==="planning" && key!=="stop") return;
  if (key === "revise" && t.state !== "asking") {
    revise(t);
    return;
  }
  if (key === "finish") {
    finishRun(g, t, t.run);
    return;
  }
  if (key === "approve") {
    if (t.state !== "review" || n !== t.versions.length) return;
    const stamp = pendingId(t);
    dialog(
      "确认交付",
      `<b>${esc(fileName(t, n))}</b><p class="reason">通过后会把这一版标为最终稿，可在任务详情里查看和下载。不会写入本机目录或发布到外部。</p>${revisionView(t, last(t), true)}`,
      "确认交付",
      () => {
        if (!guard(t, stamp)) return;
        deliver(g, t);
        modal.close();
        update(true);
        toast("已通过 v" + n + "，已标记为最终稿");
      },
    );
    return;
  }
  if (key === "stop") {
    const stamp = pendingId(t);
    dialog(
      "取消任务",
      "<p>停止这项任务的后续执行，保留已有材料和历史版本。</p>",
      "确认取消任务",
      () => {
        if (!guard(t, stamp)) return;
        t.state = "cancelled";
        schedule(g, t);
        noteEvent(t, "林一 取消了任务");
        modal.close();
        update();
        toast("任务已取消");
      },
    );
    return;
  }
  if (key === "take") {
    t.mode = "manual";
    noteEvent(t, "林一 接管了任务");
    if (t.state === "running") t.state = "paused";
  }
  if (key === "return") {
    t.mode = "host";
    t.lead = g.lead;
    noteEvent(t, "林一 交还给 " + nameOf(t.lead) + " 托管，保留定稿确认");
    if (t.state === "paused") resumeTask(g, t);
  }
  if (key === "pause" && t.state === "running") {
    t.state = "paused";
    noteEvent(t, "林一 暂停了执行");
  }
  if (key === "resume" && t.state === "paused") {
    resumeTask(g, t);
    noteEvent(t, "林一 恢复了执行");
  }
  schedule(g, t);
  update();
  if (modal.open) showTask(t);
}
