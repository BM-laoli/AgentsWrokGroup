// One policy per Agent identity. A plan approval or a tool receipt never changes it.
const behaviorLabels = { chat: "Chat", plan: "Plan", agent: "Agent" };
const accessLabels = { read: "只读", workspace: "工作区访问", full: "完全访问", custom: "自定义" };
const ruleLabels = { write: "修改工程文件", terminal: "运行终端命令", network: "访问网络", install: "安装依赖", outside: "操作工程外文件" };
const workspaceRules = { write: "allow", terminal: "allow", network: "ask", install: "ask", outside: "ask" };
function defaultExecution(id) {
  const rules = { ...workspaceRules };
  if (id === "a3" || id === "a5") {
    for (const key in rules) rules[key] = "deny";
    rules[id === "a3" ? "network" : "terminal"] = "allow";
  }
  return {
    mode: id === "a0" ? "plan" : "agent",
    access: id === "a0" ? "read" : ["a3","a5"].includes(id) ? "custom" : "workspace",
    delegate: true, request: true, rules,
  };
}
function executionOf(a) {
  return a?.execution || defaultExecution(a?.id);
}
function executionLabel(a) {
  const p = executionOf(a);
  return behaviorLabels[p.mode] + " · " + accessLabels[p.access] + (p.delegate ? " · 可委派" : "");
}
function executionSettings(p, toggle) {
  const descriptions = {
    read: "仅可阅读工程。可在群里交付分析或计划，不能改文件、运行命令或联网。",
    workspace: "可在工程内编辑文件、运行本地命令。联网、安装依赖或操作工程外文件需要授权。",
    full: "可直接修改工程外文件、运行命令、联网和安装依赖。不会逐次询问。",
    custom: "分别设置工具的访问权限。任一必需操作被禁止时，整个调用都会被阻止。",
  };
  return `<div class="configTitle"><h3>工作模式</h3><small>所有工程共用</small></div>
    <div class="policyChoices">${[["chat","讨论","message-circle"],["plan","规划","clipboard-list"],["agent","执行","play"]].map(
      ([key,label,symbol])=>`<button data-edit="behavior:${key}" type="button" aria-pressed="${key===p.mode}">
        ${icon(symbol,16)}${behaviorLabels[key]}<span>${label}</span></button>`).join("")}</div>
    <p class="policyHint">${{
      chat: "只讨论和分析，不接手执行任务。",
      plan: "先提出计划，等你批准后再执行。下次接到新任务仍先规划。",
      agent: "接到任务后，在下方设定的权限内直接执行。",
    }[p.mode]}</p>
    <div class="configTitle configBreak"><label for="accessPreset"><b>访问权限</b></label>
      <select id="accessPreset">${Object.entries(accessLabels).map(([k,label])=>catalogOption(k,label,p.access===k)).join("")}</select></div>
    <p class="policyHint ${p.access==="full"?"caution":""}">${descriptions[p.access]}</p>
    ${p.access==="custom" ? `<div class="policyRules">${Object.entries(ruleLabels).map(([key,label])=>
      `<label>${label}<select data-rule="${key}">${[["deny","禁止"],["ask","需确认"],["allow","允许"]].map(
        ([k,v])=>catalogOption(k,v,k===p.rules[key])).join("")}</select></label>`).join("")}</div>` : ""}
    <div class="configTitle configBreak"><h3>协作</h3></div>
    <label class="settingRow"><span>允许委派其他 Agent<small>接手人使用自己的权限。</small></span>${toggle("delegate","允许委派其他 Agent",p.delegate)}</label>
    <label class="settingRow"><span>允许向我申请授权<small>关闭后，需确认的操作会被阻止。</small></span>${toggle("request","允许向我申请授权",p.request)}</label>
    <p class="demoNote">${icon("shield-check",15)}设置跟随此 Agent，Skills 也受相同权限限制。原型只模拟操作。</p>`;
}
function toolDecision(a, keys) {
  const p = executionOf(a);
  if (p.mode === "chat" || p.access === "read") return "deny";
  if (p.access === "full") return "allow";
  const rules = p.access === "custom" ? p.rules : workspaceRules;
  if (keys.some(k => rules[k] !== "allow" && rules[k] !== "ask")) return "deny";
  if (keys.some(k => rules[k] === "ask")) return p.request ? "ask" : "deny";
  return "allow";
}

// A single plan can cover several named participants. Task state records only
// the decision, never a copy of someone's mode or a group-wide permission.
function planFor(g, t, ids, time, roster = db.agents) {
  const members = [...new Set(ids)].map(id=>roster.find(a=>a.id===id)).filter(Boolean);
  const planner = members.find(a=>executionOf(a).mode==="plan");
  if (!planner) return false;
  t.state = "planning";
  t.proposal = { by: planner.id, revision: 1 };
  t.history.push([time, planner.name + " 提交计划，等待林一确认"]);
  g.messages.push({ who: planner.id, time, plan:t.id, proposal:1,
    text: petProject(t) ? "@林一 我把计时和美术拆成两条线，汇合后再组装桌宠。确认后我就安排大家开工。"
      : "@林一 这是我的分工建议，请确认目标和步骤。批准后再开始执行。" });
  return true;
}
function planProblem(t) {
  const ids = [...new Set([t.owner, ...(t.mode==="manual"?[]:[t.lead]), ...(t.steps || t.prep).map(s=>s.by)])];
  const chatOnly = ids.find(id=>executionOf(agent(id)).mode==="chat");
  if (chatOnly) return { by:chatOnly, reason:"处于 Chat 模式，只参与讨论" };
  if (t.mode!=="manual" && ids.length>1 && !executionOf(agent(t.lead)).delegate)
    return { by:t.lead, reason:"未开启委派权限" };
}
function requestFor(t) {
  return t.requests?.at(-1);
}
function taskPhase(t) {
  if (t.state !== "running") return t.state;
  const state = requestFor(t)?.status;
  return state === "pending" ? "permission" : ["denied","blocked"].includes(state) ? "blocked" : t.state;
}
function pendingActor(t) {
  return ["permission","blocked"].includes(taskPhase(t)) ? requestFor(t).by : t.state === "planning" ? t.proposal.by : t.owner;
}
function pendingDescription(t) {
  const phase = taskPhase(t);
  if (phase === "planning") return petProject(t) ? "请确认开发计划" : "请确认任务计划";
  if (phase === "permission") return requestFor(t).title;
  return t.state === "asking" ? "@林一 · 2 个问题" : "提交 v" + t.versions.length;
}
