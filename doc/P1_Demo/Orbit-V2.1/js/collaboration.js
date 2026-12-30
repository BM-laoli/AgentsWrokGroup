// Chat, the pinned summary, the members panel and 协作 all read the same assignments.
// "after" is a dependency within one assignment, never a group-wide ordering.
function suggestedLayout(goal) {
  if (/并行调研|分别调研|各自调研|并行调查|分别调查|并行研究/.test(goal)) return "parallel";
  if (/SDD|软件设计说明书/i.test(goal)) return "plan";
  return "";
}

// Offline templates let a group start more than one kind of collaboration.
function planWork(g, t, helpers, people) {
  const directed = people.filter((id) => id !== g.lead);
  const team = helpers?.map((a) => a.id) ?? (directed.length
    ? directed : g.members.filter((id) => id !== g.lead && id !== t.owner).slice(0, t.layout === "plan" ? 1 : 2));
  const workers = [...new Set([t.owner, ...team])];
  if (t.layout === "parallel") {
    const topics = new Map([
      ["视觉设计", "对比界面布局"], ["文案策划", "对比提示文案"], ["调研分析", "整理竞品案例"],
      ["前端开发", "调研交互实现"], ["质量审核", "排查体验问题"], ["项目统筹", "梳理调研范围"],
    ]);
    t.steps = workers.map((by) => {
      const role = agent(by).role;
      return { by, name: topics.get(role) || role + "方向", result: "已整理" + role + "方面的观察和待验证问题。" };
    });
  } else {
    const reviewers = workers.length > 1 ? workers.slice(1) : [t.owner];
    t.steps = [
      { by: g.lead, name: "确定设计范围", result: t.goal, done: true },
      { by: t.owner, name: "定义模块与接口", result: "列出模块边界、输入输出和接口约束。", after: 0 },
      { by: t.owner, name: "补充异常处理", result: "说明异常分支、恢复方式和降级条件。", after: 1 },
      ...reviewers.map((by, i) => ({
        by, name: reviewers.length === 1 ? "核对验收用例" : agent(by).role + "评审",
        result: "核查需求覆盖和验收用例。", after: i + 2,
      })),
    ];
  }
  return workers;
}
function announceWork(g, t, workers, inferred) {
  const mentions = workers.map((id) => "@" + nameOf(id)).join("、");
  const intro = t.layout === "plan"
    ? "已确定范围。@" + assignee(t) + " 先写模块接口，再补异常处理。" +
      (workers.length > 1 ? workers.slice(1).map((id) => "@" + nameOf(id)).join("、") + " 随后评审。" : "最后核对验收用例。")
    : mentions + " 分别调研，各自把发现发到群里。";
  post(g, g.lead, "「" + t.title + "」" + intro, { plan: t.id, inferred });
  for (const id of workers) {
    const jobs = workOf(t).filter((j) => j.by === id && j.state !== "done");
    if (id === g.lead || !jobs.length) continue;
    const first = jobs[0];
    const assignment = first.state === "queued" ? "等「" + first.wait.name + "」完成后，我接手" : "我来做";
    post(g, id, "@" + nameOf(g.lead) + " " + assignment + "「" + first.name + "」。", { topic: t.id, collaboration: true });
  }
}
function workOf(t) {
  if (petProject(t)) return petJobs(t);
  if (!t.steps) return [
    ...t.prep.map((p, i) => ({ t, by: p.by, name: p.name, state: t.proposal && !t.proposal.approved ? t.state : "done", material: i })),
    { t, by: t.owner, name: t.title, state: t.state },
  ];
  return t.steps.map((s, index) => {
    const wait = t.steps[s.after];
    const state = s.done ? "done" : !live(t) ? t.state :
      wait && !wait.done ? "queued" : t.state;
    return { t, by: s.by, name: s.name, index, state, wait };
  });
}
const workLabel = (state) => state === "done" ? "已完成" : state === "queued" ? "待执行" : phases[state];
function assignmentsFor(g, id) {
  const jobs = [];
  for (const t of g.tasks.filter(live)) {
    const open = workOf(t).filter((job) => job.state !== "done");
    if (!open.length && t.owner === id) jobs.push({ t, name: t.title, state: t.state, by: id });
    else jobs.push(...open.filter((job) => job.by === id));
  }
  const order = ["permission", "blocked", "planning", "running", "asking", "review", "paused", "queued"];
  return jobs.sort((a, b) => order.indexOf(a.state) - order.indexOf(b.state));
}
function assignmentInfo(job) {
  if (job.state === "queued") return "等「" + job.wait.name + "」完成";
  return job.t.title;
}
function simulateButton(job) {
  if (job.index == null || job.state !== "running") return "";
  const label = petProject(job.t) && petProbe(job.t.steps[job.index]) ? "模拟输出" : "模拟完成";
  return `<button class="advance" data-act="advance:${job.t.id}:${job.index}" title="${label}「${esc(job.name)}」">${icon("chevrons-right", 14)}${label}</button>`;
}
function advanceStep(g, t, index) {
  const job = workOf(t)[index];
  if (!t.steps || job?.state !== "running") return;
  if (petProject(t)) return advancePet(g, t, index);
  const step = t.steps[index];
  step.done = true;
  noteEvent(t, nameOf(step.by) + " 完成「" + step.name + "」");
  const next = workOf(t).filter((j) => j.wait === step && j.state === "running");
  const handoff = next.map((j) => j.by === step.by
    ? "接下来我会" + j.name + "。"
    : "@" + nameOf(j.by) + " 可以开始" + j.name + "了。").join("");
  post(g, step.by, "「" + step.name + "」已完成。" + step.result + handoff, { topic: t.id, collaboration: true });
  flowId = t.id;
  if (t.steps.every((s) => s.done)) {
    finishRun(g, t, t.run);
  } else {
    update(tab === "chat" && !modal.open);
    if (modal.open && modal.dataset.watch === t.id) showTask(t);
  }
  toast(handoff || "已完成「" + step.name + "」");
}
function workStatus(state) {
  const symbol = state === "running" ? '<span class="busyMark"></span>'
    : icon(state === "done" ? "circle-check" : state === "paused" ? "pause" : "clock-3", 13);
  return `<span class="workStatus ${state}">${symbol}${workLabel(state)}</span>`;
}

let expandedAgent = "";
function activity(g, id) {
  const jobs = assignmentsFor(g, id);
  if (!jobs.length) return { label: "", detail: "" };
  const job = jobs[0], open = expandedAgent === id;
  const waiting = jobs.filter((j) => j.state === "queued").length;
  const others = jobs.filter((j) => j.state !== "queued" && j !== job);
  const title = jobs.map((j) => workLabel(j.state) + " · " + j.name).join("\n");
  const count = job.state === "queued" ? waiting - 1 : waiting;
  const label = `<button class="workTag" data-act="activity:${id}" aria-expanded="${open}" aria-controls="work-${id}" title="${esc(title)}">
    ${workStatus(job.state)}<span class="cut">${esc(job.name)}</span>${others.length ? "<b>+" + others.length + "</b>" : ""}
    ${count ? "<span class='backlog'>排队 " + count + "</span>" : ""}${icon("chevron-down", 13)}</button>`;
  const detail = `<div class="agentJobs" id="work-${id}" ${open ? "" : "hidden"}>${jobs.map((j) =>
    `<div class="jobLine">${workStatus(j.state)}
      <button class="jobName grow" data-act="task:${j.t.id}"><b>${esc(j.name)}</b>
      ${j.name !== j.t.title ? "<small>" + esc(j.t.title + (j.state === "queued" ? " · " + assignmentInfo(j) : "")) + "</small>" : ""}</button>
      ${simulateButton(j) || action("intervene:" + j.t.id + ":" + id, "介入", "message-circle", "intervene")}</div>`).join("")}</div>`;
  return { label, detail };
}

function workBoard(t) {
  const jobs = workOf(t);
  const row = (job) => {
    const { by, state, name, index, material } = job;
    const title = material != null && state === "done" ? action("prep:" + t.id + ":" + material, esc(name), "file-text", "materialLink")
      : `<b>${esc(index == null ? heading(t) : name)}</b>`;
    return `<div class="workItem">
      ${t.layout === "plan" ? `<span class="stepNumber">${index + 1}</span>` : ""}
      <span class="jobOwner">${bot(agent(by).color, 24)}<span class="cut">${esc(nameOf(by))}</span></span>
      <div class="grow">${title}${state === "queued" ? "<small>" + esc(assignmentInfo(job)) + "</small>" : ""}</div>
      ${workStatus(state)}${simulateButton(job)}
    </div>`;
  };
  if (t.layout === "parallel") {
    const people = [...new Set(jobs.map((job) => job.by))];
    return `<div class="branches">${people.map((id) =>
      `<section><div class="branchOwner">${bot(agent(id).color, 26)}<b class="cut">${esc(nameOf(id))}</b></div>${jobs
        .filter((job) => job.by === id)
        .map((j) => `<div class="branchJob">${workStatus(j.state)}<span>${esc(j.name)}</span>${simulateButton(j)}</div>`).join("")}</section>`
    ).join("")}</div>`;
  }
  return `<div class="workList ${t.layout === "plan" ? "ordered" : ""}">${jobs.map(row).join("")}</div>`;
}
function workType(t) {
  if (petProject(t)) return "按输出分派";
  if (t.layout === "plan") return "按步骤推进";
  if (t.layout === "parallel") return "并行调研";
  return t.prep.length ? "多人分工" : "独立任务";
}

// Columns keep the parent assignment visible while filtering individual jobs.
let jobFilter = "all", collaborationMode = "board";
function selectedCollaboration(g) {
  return taskOf(flowId, g) || g.tasks.find(live) || g.tasks[0];
}
function viewSwitch() {
  const mode = (key, label, symbol) => `<button data-act="collabMode:${key}" aria-pressed="${collaborationMode === key}">${icon(symbol, 15)}${label}</button>`;
  return `<div class="viewSwitch" role="group" aria-label="协作视图">${mode("board", "面板", "kanban")}${mode("graph", "流程图", "workflow")}</div>`;
}
function graphView(g, t) {
  const options = g.tasks.map((x) =>
    `<option value="${x.id}" ${x === t ? "selected" : ""}>${esc(x.title)} · ${phases[x.state]}</option>`
  ).join("");
  return `<section class="pane collabSpace graphSpace" aria-label="协作流程图">
    <div class="boardTools">${viewSwitch()}
      <label class="graphPicker">${icon("git-branch", 15)}<b class="cut">${esc(t.title)}</b>${icon("chevron-down", 14)}
        <select id="selectCollaboration" aria-label="选择协作">${options}</select>
      </label>
      ${badge(t.state)}${laneProgress(workOf(t))}
      <div class="graphLinks">${petProject(t) ? btn("petRestart", "rotate-ccw", "再演练一次", "laneIcon", 16) : ""}${btn("task:" + t.id, "ellipsis", "任务详情", "laneIcon", 18)}${interveneButton(t)}</div>
    </div>
    ${flowGraph(g, t)}
  </section>`;
}
function laneProgress(jobs) {
  const done = jobs.filter((j) => j.state === "done").length;
  return `<span class="laneProgress" aria-label="已完成 ${done} 项，共 ${jobs.length} 项">
    <span class="miniRing" style="--fraction:${100 * done / jobs.length}%"></span>${done}/${jobs.length}</span>`;
}
function jobMark(state) {
  if (state === "running" || state === "queued")
    return `<span class="jobMark ${state === "running" ? "inProgress" : "pendingJob"}" aria-hidden="true"></span>`;
  return icon({ done: "circle-check", paused: "pause", asking: "message-circle", review: "circle-dot" }[state] || "clock-3", 14);
}
function boardEntry(job, queued = []) {
  const { t, state, by, name, index, material, wait } = job;
  const title = material != null && state === "done" ? "prep:" + t.id + ":" + material : "task:" + t.id;
  const step = t.layout === "plan" ? `<span class="jobIndex">${String(index + 1).padStart(2, "0")}</span>` : "";
  const next = queued.map((j) =>
    `<button class="nextJob" data-act="task:${t.id}" title="${esc(assignmentInfo(j))}">
      ${icon("corner-down-right", 13)}<span class="cut">${esc(j.name)}</span><small>排队中</small>
    </button>`).join("");
  const note = state === "queued" ? `<span class="depends cut" title="${esc(assignmentInfo(job))}">等待「${esc(wait.name)}」</span>` : "";
  return `<section class="boardEntry" data-phase="${state}">
    <div class="entryState">${jobMark(state)}${state === "queued" ? "排队中" : workLabel(state)}
      ${note}${simulateButton(job)}</div>
    <button class="entryBody" data-act="${title}" title="${esc(name)} · ${material != null ? "查看材料" : "任务详情"}">
      ${step}<strong>${esc(name)}</strong>
      <span class="entryPerson">${bot(agent(by).color, 22)}<span class="cut">${esc(nameOf(by))}</span></span>
    </button>${next ? `<div class="nextJobs">${next}</div>` : ""}
  </section>`;
}
function laneEntries(t, jobs) {
  if (t.layout !== "parallel" || jobFilter !== "all") return jobs.map((j) => boardEntry(j)).join("");
  // Keep each person's upcoming work under their current assignment.
  return [...new Set(jobs.map((j) => j.by))].map((id) => {
    const own = jobs.filter((j) => j.by === id);
    const queue = own.filter((j) => j.state === "queued");
    const first = own.find((j) => ["running", "paused"].includes(j.state));
    return own.filter((j) => !first || j.state !== "queued")
      .map((j) => boardEntry(j, j === first ? queue : [])).join("");
  }).join("");
}
function collaborationLane(t, jobs) {
  const visible = jobs.filter((j) => jobFilter === "all" || jobFilter === j.state);
  if (!visible.length) return "";
  const symbol = t.layout === "plan" ? "git-branch" : t.layout === "parallel" ? "panels-top-left" : "list-checks";
  const toggle = t.state === "running" ? btn("pause:" + t.id, "pause", "暂停", "laneIcon", 15)
    : t.state === "paused" ? btn("resume:" + t.id, "play", "继续执行", "laneIcon", 15) : "";
  return `<article class="lane" id="card-${t.id}" aria-label="${esc(t.title)}">
    <header class="laneHead">
      <div class="laneMain">
        <button class="laneTitle" data-act="task:${t.id}" title="${esc(t.title)} · 任务详情">
          <span class="laneSymbol ${t.layout === "parallel" ? "parallelMark" : ""}">${icon(symbol, 16)}</span>
          <span class="cut">${esc(t.title)}</span></button>
        ${laneProgress(jobs)}
        ${btn("task:" + t.id, "ellipsis", "任务详情", "laneIcon", 18)}
      </div>
      <div class="laneMeta"><span class="grow cut">${workType(t)}<span class="separator">·</span>${esc(ownerName(t))} 统筹</span>
        ${petProject(t) ? action("petGraph:" + t.id, "流程图", "git-branch", "laneJoin") : ""}${toggle}${btn("jumpChat:" + t.id, "messages-square", "群内消息", "laneIcon", 15)}
        ${action("intervene:" + t.id, "介入", "corner-down-right", "laneJoin")}
      </div>
    </header>
    ${needsUser(t) || t.state === "paused" || taskPhase(t)==="blocked" ? `<button class="laneNotice" data-act="${t.state === "paused" ? "resume" : "task"}:${t.id}">
      ${jobMark(taskPhase(t))}${phases[taskPhase(t)]}<span>${taskPhase(t)==="blocked"?"查看原因":taskPhase(t)==="permission"?"查看申请":t.state==="planning"?"确认计划":t.state === "paused" ? "继续执行" : t.state === "asking" ? "回答问题" : "查看版本"}${icon("chevron-right", 13)}</span></button>` : ""}
    ${laneEntries(t, visible)}
  </article>`;
}
function collaborationView(g) {
  if (collaborationMode === "graph" && g.tasks.length) return graphView(g, selectedCollaboration(g));
  const active = g.tasks.filter(live), ended = g.tasks.filter((t) => !live(t));
  const lanes = active.map((t) => ({ t, jobs: workOf(t) }));
  const jobs = lanes.flatMap((lane) => lane.jobs);
  const counts = new Map();
  for (const j of jobs) counts.set(j.state, (counts.get(j.state) || 0) + 1);
  if (!counts.has(jobFilter)) jobFilter = "all";
  const states = ["all", "planning", "permission", "blocked", "running", "queued", "asking", "review", "paused", "done"];
  const filters = states.filter((s) => s === "all" || counts.has(s)).map((state) =>
    `<button class="phaseFilter" data-act="jobFilter:${state}" data-phase="${state}" aria-pressed="${state === jobFilter}">
      ${state === "all" ? "全部" : jobMark(state) + (state === "queued" ? "排队中" : workLabel(state)) + "<span>" + counts.get(state) + "</span>"}
    </button>`).join("");
  return `<section class="pane collabSpace" aria-label="${active.length} 项协作">
    <div class="boardTools">
      ${g.tasks.length ? viewSwitch() : ""}
      <div class="phaseFilters" role="group" aria-label="按执行状态查看">${filters}</div>
      ${newTaskButton()}
    </div>
    <div class="laneGrid">${lanes.map(({ t, jobs }) => collaborationLane(t, jobs)).join("")}</div>
    ${ended.length ? `<details class="finishedWork"><summary>已结束 <span>${ended.length}</span></summary>${ended.map((t) => taskRow(t)).join("")}</details>` : ""}
    ${!active.length ? empty(ended.length ? "本群协作已结束" : "在群里发起任务后，可以在这里查看分工和进度。", "git-branch") : ""}
  </section>`;
}
