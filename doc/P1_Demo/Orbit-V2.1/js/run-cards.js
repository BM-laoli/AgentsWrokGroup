// Approvals are historical chat messages linked to an exact task and revision.
function planCard(t, revision, expanded = false) {
  const active = t.state === "planning" && revision === t.proposal.revision;
  if (!active) {
    const result = revision !== t.proposal.revision ? "已更新" : t.proposal.approved ? "已批准" : "已取消";
    return action("task:"+t.id, esc(t.title)+" · 计划"+result, "clipboard-list", "ref");
  }
  const steps = t.steps || [...t.prep,{by:t.owner,name:heading(t)}];
  const note = t.feedback?.at(-1);
  const key = t.id + ":" + revision;
  return `<section class="runCard proposalCard">
    <header>${petProject(t)?'<img src="./assets/potato.svg" alt="" width="34" height="34">':icon("clipboard-list",20)}
      <div class="grow"><strong>${esc(t.title)}</strong><small>Plan · ${steps.length} 项分工${revision>1?" · 第 "+revision+" 版":""}</small></div>${badge("planning")}</header>
    ${expanded?`<p>${esc(t.goal)}</p>`:""}
    <ol>${steps.map((s,i)=>`<li><span>${String(i+1).padStart(2,"0")}</span><b class="grow">${esc(s.name)}</b>
      ${bot(agent(s.by).color,20)}<span class="cut">${esc(nameOf(s.by))}</span>
      ${expanded?`<small>${esc(s.expected || s.result || s.text || "生成初稿，提交验收。")}</small>`:""}</li>`).join("")}</ol>
    ${note?`<p class="planNote">补充要求 · ${esc(note)}</p>`:""}
    <footer>${expanded?"":action("task:"+t.id,"完整计划","file-text","textBtn")}
      ${action("editPlan:"+key,"修改计划","pencil","outline")}
      ${action("acceptPlan:"+key,"批准并执行","play","primary")}</footer>
  </section>`;
}
function editPlan(g,t,n) {
  if (t.state !== "planning" || n !== t.proposal.revision) return;
  dialog("修改计划", `<b>${esc(t.title)}</b><label for="planNote" class="field">补充要求</label>
    <textarea rows="3" id="planNote" name="note" maxlength="600" placeholder="例如，休眠唤醒后计时误差要小于 1 秒" required>${esc(t.feedback?.at(-1))}</textarea>
    <small>保留分工，更新验收要求后再确认。</small>`, "更新计划", data=>{
    const note = data.get("note").trim();
    if (!note) return "请填写补充要求";
    if (t.state !== "planning" || n !== t.proposal.revision) return "计划已有更新";
    post(g,"me","@"+nameOf(t.proposal.by)+" "+note,{topic:t.id});
    amendPlan(g,t,note);
  });
}
function amendPlan(g,t,note) {
  (t.feedback ??= []).push(note);
  noteEvent(t,"林一更新计划要求 · "+note);
  post(g,t.proposal.by,"@林一 已把这条要求加进计划，请确认后再开工。",{plan:t.id,proposal:++t.proposal.revision});
  returnToRun(t);
}
function returnToRun(t) {
  modal.close();
  tab="chat";
  expandedPin=false;
  expandedAgent="";
  flowId=t.id;
  if (innerWidth<=1080) details=false;
  update(true);
}
function acceptPlan(g,t,n) {
  if (t.state!=="planning" || t.proposal.revision!==n) return;
  const problem = planProblem(t);
  if (problem) {
    dialog("暂时无法执行",`<p>${esc(nameOf(problem.by))} ${problem.reason}。可以先调整该 Agent，再回来批准计划。</p>
      <div class="control">${action("execution:"+problem.by,"查看 Agent 设置","shield-check","primary")}</div>`);
    return;
  }
  t.proposal.approved = true;
  noteEvent(t,"林一批准第 "+n+" 版计划");
  post(g,"me","@"+nameOf(t.proposal.by)+" 计划通过，开始执行。",{topic:t.id});
  if (petProject(t)) dispatchPet(g,t);
  else dispatchWork(g,t);
  returnToRun(t);
}

const toolResults = { once:"仅允许本次", task:"本任务期间允许", denied:"已拒绝", blocked:"权限受限", auto:"已允许" };
function petTool(s) {
  if (s.key==="clock") return {
    title:"安装 PyQt5", command:"python -m pip install PyQt5",
    reason:"计时服务要和桌宠窗口联调，项目虚拟环境里还缺 PyQt5。我可以联网安装吗？",
    keys:["write","terminal","network","install"], scope:"项目虚拟环境 .venv",
  };
  return { title:s.name, keys:s.round?["terminal"]:["write"],
    reason:s.round ? "需要在工作区运行联调测试，请确认。" : "需要在工作区写入「"+s.name+"」的成果，请确认。",
    scope:"工程工作区" };
}
function describeTool(g,t,r,time,roster) {
  const name = roster.find(a=>a.id===r.by).name;
  const success = ["task","once","auto"].includes(r.status);
  const note = r.status==="pending" ? "申请授权" : success ? "已获授权" : "未获授权";
  t.history.push([time,name+" "+note+" · "+r.title+(r.status==="pending"?"":" · "+toolResults[r.status])]);
  if (success) {
    const pico = roster.find(a=>a.id==="a5").name;
    const text = r.key==="clock" ? "已在 .venv 安装 PyQt5（模拟）。@"+pico+" 我继续测试休眠唤醒后的计时误差。"
      : "权限已确认，继续「"+r.title+"」。";
    g.messages.push({who:r.by,time,text,topic:t.id,collaboration:true});
  }
}
function checkPetTool(g,t,step,time = now(),roster = db.agents) {
  const tool = petTool(step), a = roster.find(a=>a.id===step.by);
  const decision = toolDecision(a,tool.keys);
  const previous = t.requests.findLast(r=>r.by===step.by && r.path===g.path &&
    (r.key===step.key || (r.status==="task" && r.scope===tool.scope && r.command===tool.command && tool.keys.every(k=>r.keys.includes(k)))));
  if (decision!=="deny" && previous && ["once","task","auto"].includes(previous.status)) return true;
  if (decision==="allow" && step.key!=="clock") return true;
  if (["blocked","permission"].includes(taskPhase(t))) {
    toast("请先处理上一条权限申请");
    return false;
  }
  const r = { ...tool, by:step.by, key:step.key, path:g.path,
    status:decision==="allow"?"auto":decision==="ask"?"pending":"blocked" };
  const index = t.requests.push(r)-1;
  if (r.status!=="auto") {
    g.messages.push({who:r.by,time,topic:t.id,collaboration:true,toolRequest:index,
      text:"@林一 "+(decision==="ask"?r.reason:"当前设置不允许我执行「"+r.title+"」，这一步已停止。")});
  }
  describeTool(g,t,r,time,roster);
  return decision==="allow";
}
function permissionCard(t,index) {
  const r = t.requests[index], key = t.id+":"+index;
  const active = requestFor(t)===r && t.state==="running";
  const pending = active && r.status==="pending";
  const retry = active && ["denied","blocked"].includes(r.status);
  if (!pending && !retry) {
    const status = toolResults[r.previousStatus || r.status] || (t.state==="paused"?"已暂停":"已失效");
    return action("task:"+t.id,esc(r.title+" · "+status),"shield-check","ref");
  }
  const note = r.status==="denied"?"已拒绝，本次没有执行。":r.status==="blocked"?"检查此 Agent 的设置后可以重试。"
    :"仅授权 "+nameOf(r.by)+" 在此任务中"+r.title+"，不改变 Agent 设置。";
  return `<section class="runCard permitCard">
    <header>${icon("shield-check",20)}<div class="grow"><strong>${pending?"申请权限":"操作已停止"} · ${esc(r.title)}</strong>
      <small>${esc(t.title)} · 模拟操作</small></div></header>
    <div class="permitInfo">${r.command?`<code>${esc(r.command)}</code>`:""}
      <div>${icon("folder",14)}<span>${esc(r.path)} · ${r.scope}</span></div>
      <small>${esc(note)}</small></div>
    <footer>${pending? action("denyTool:"+key,"拒绝","","danger")+
      action("allowTask:"+key,"本任务期间允许","","outline")+
      action("allowOnce:"+key,"仅允许本次","check","primary")
      : (r.status==="blocked"?action("execution:"+r.by,"Agent 设置","sliders-horizontal","textBtn"):"")+
        action("retryTool:"+key,r.status==="denied"?"重新申请":"重新检查","rotate-ccw","outline")}</footer>
  </section>`;
}
function answerTool(g,t,index,choice) {
  const r = t.requests?.[index];
  if (!r || t.state!=="running" || r!==requestFor(t)) return;
  if (choice==="retryTool") {
    if (!["denied","blocked"].includes(r.status)) return;
    r.previousStatus=r.status;
    r.status="retired";
    checkPetTool(g,t,t.steps.find(s=>s.key===r.key));
  } else {
    if (r.status!=="pending") return;
    const decision = toolDecision(agent(r.by),r.keys);
    r.status = choice==="denyTool"?"denied":decision==="deny" || r.path!==g.path?"blocked":choice==="allowTask"?"task":"once";
    describeTool(g,t,r,now(),db.agents);
  }
  returnToRun(t);
}
