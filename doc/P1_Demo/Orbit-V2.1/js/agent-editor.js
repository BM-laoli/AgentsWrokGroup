function agentForm(id, page = "basic") {
  const original = db.agents.find(a => a.id === id);
  const draft = original ? JSON.parse(JSON.stringify(original)) : {
    execution: defaultExecution(), mcpIds: [], name: "", role: "", color: db.agents.length % palette.length,
    profiles: [{ root: "", prompt: "", useMemory: true, skills: [] }],
  };
  if (!original) {
    const first = db.providers.find(v=>v.models.some(m=>!m.example)) || db.providers[0];
    configureLLM(draft.profiles[0],first,first.models.find(m=>!m.example) || first.models[0]);
  }
  const configs = draft.profiles;
  const groups = original ? db.groups.filter(g=>g.members.includes(id)) : [];
  const paths = [...new Set([pendingGroup?.path,...db.groups.map(g=>g.path),...configs.map(c=>c.root)].filter(Boolean))];
  const inProject = q => q.root !== "";
  let p = (!library && profileFor(draft, current().path)) || profileFor(draft, "") || configs[0];
  let openSkill = -1;
  const tabs = [["basic","基本设置","user-round"],["model","模型与参数","sliders-horizontal"],["skills","Skills","wand-sparkles"],["mcp","MCP","workflow"],["execution","权限与执行","shield-check"]];
  const title = q => inProject(q) ? ((q.root || '').trim().split(/[\\/]/).filter(Boolean).at(-1) || "新工程") : "全局默认";
  const configBtn = (key, text, symbol, selected) => `<button type="button" data-edit="${key}" aria-pressed="${selected}">
    ${icon(symbol,16)}<span class="cut">${esc(text)}</span>${key === "skills" ? `<small>${p.skills.length}</small>` : ""}</button>`;
  const toggle = (key, label, value) => `<input class="toggleSwitch" type="checkbox" role="switch" aria-label="${label}" data-prop="${key}" ${value ? "checked" : ""}>`;
  function identity() {
    return `<div class="agentMark">${bot(draft.color,42)}<div class="grow"><b class="cut">${esc(draft.name || "新 Agent")}</b>
      <small class="cut">${esc(draft.role || "待设置职责")}</small></div></div>`;
  }
  function pathView() {
    return `<div class="pathPreview">${icon("folder",15)}<code>${esc(directoryFor(draft.name,p))}</code></div>`;
  }
  function basicSettings() {
    const global = !inProject(p);
    return `<div class="configTitle"><h3>身份与职责</h3>${id ? `<small>已加入 ${groups.length} 个群聊</small>` :
      `<select id="tpl" aria-label="角色模板"><option value="">从角色模板开始</option>${defaults.map((d,i)=>catalogOption(i,d[1],false)).join("")}</select>`}</div>
      <div class="swatches">${palette.map((_,i)=>`<button type="button" data-edit="color:${i}" aria-label="头像 ${i+1}" aria-pressed="${draft.color===i}" class="${draft.color===i?"picked":""}">${bot(i,32)}</button>`).join("")}</div>
      <div class="configPair">${field("名称","aname",draft.name,"例如 Atlas",18)}${field("职责","role",draft.role,"例如 项目统筹",25)}</div>
      ${configs.length > 1 ? "<small>名称、头像和职责在各工程间共享。</small>" : ""}
      <div class="configTitle configBreak"><h3>配置位置</h3>
        <div class="configPills">${[["global","全局复用"],["project","指定工程"]].map(([k,v])=>
          `<button type="button" data-edit="scope:${k}" aria-pressed="${global === (k==="global")}">${v}</button>`).join("")}</div></div>
      ${global ? `<small>拉进群即可复用。若有同路径的项目配置，优先使用项目配置。</small>` :
        `<label class="field" for="projectRoot">工程目录</label>
        <div class="rootPicker"><input id="projectRoot" maxlength="220" placeholder="输入工程根目录" value="${esc(p.root)}">
        <select id="knownProject" aria-label="从已有工作区选择"><option value="">选择工作区</option>${paths.map(path=>{
          const g = db.groups.find(x=>x.path===path);
          const used = configs.some(q=>q!==p && projectKey(q.root)===projectKey(path));
          return `<option value="${esc(path)}" ${used?"disabled":""}>${esc(g ? g.name+" · "+path : path)}${used?"（已配置）":""}</option>`;
        }).join("")}</select></div>
        <small>在工作区路径匹配的群聊中生效。提示词、模型和 Skills 独立保存。</small>`}
      <div id="agentLocation">${pathView()}</div>
      <label class="field" for="prompt">系统提示词</label>
      <textarea id="prompt" maxlength="12000" rows="4" placeholder="说明目标、协作方式和交付标准…">${esc(p.prompt)}</textarea>
      <label class="settingRow"><span>允许读取所在群的记忆</span>${toggle("useMemory","允许读取群记忆",p.useMemory)}</label>
      ${configs.length > 1 ? `<button type="button" class="danger removeConfig" data-edit="dropConfig">${icon("trash-2",14)}移除此配置</button>` : ""}`;
  }
  function modelSettings() {
    const v = providerOf(p), m = modelOf(p);
    return `<div class="configTitle"><h3>选择语言模型</h3></div>
      <div class="modelPicker">
        <div><label class="field" for="vendorPicker">供应商</label><select id="vendorPicker">${db.providers.map(x=>catalogOption(x.id,x.name,x===v)).join("")}</select></div>
        <div><label class="field" for="model">模型</label><select id="model">${v.models.map(x=>catalogOption(x.id,x.name+(x.example?" · 示例":""),x===m)).join("")}</select></div>
      </div>
      <div class="modelStrip">${providerMark(v)}<div class="grow"><b class="cut">${esc(m.name)}</b>
        <small class="cut">${esc(v.name)} / ${esc(m.code)}</small></div>
        ${m.example ? '<span class="configTag">演示预设</span>' : ""}</div>
      <div class="configTitle configBreak"><h3>生成参数</h3>
        <button type="button" class="textBtn" data-edit="resetParams">${icon("rotate-ccw",14)}恢复默认</button></div>
      ${m.reasoning ? `<div class="paramRow"><b>推理强度</b><div class="effort">${effortLabels.map(x=>`<button type="button" data-edit="effort:${x}" aria-pressed="${p.effort===x}">${x}</button>`).join("")}</div></div>` : ""}
      ${m.temperature ? `<div class="paramRow"><label class="between" for="tempRange"><b>温度</b><output id="tempValue">${p.temperature.toFixed(1)}</output></label>
        <input type="range" id="tempRange" min="0" max="2" step="0.1" value="${p.temperature}" aria-label="温度">
        <div class="between"><small>0 · 更稳定</small><small>2 · 更多样</small></div></div>` : ""}
      ${m.fast ? `<label class="settingRow"><span><b>Fast 快速模式</b><small>优先降低响应延迟</small></span>${toggle("fast","Fast 快速模式",p.fast)}</label>` : ""}
      <p class="demoNote">${icon("circle-help",15)}${capabilities(m).length ? "仅显示此模型配置的参数。" : "该模型使用供应商默认参数。"}可在「模型供应商」中维护参数。此处为模拟配置。</p>`;
  }
  function skillSettings() {
    return `<div class="configTitle"><h3>专属 Skills</h3>
      <button type="button" class="primary" data-edit="addSkill">${icon("plus",15)}添加 Skill</button></div>
      <p class="configHint">每个 Skill 保存在当前 Agent 的 skills 子目录中，只对这份配置生效。</p>
      ${pathView()}
      <div class="skillList">${p.skills.map((s,i)=>`<section class="skillRow">
        <div class="skillHead"><button type="button" data-edit="skill:${i}" aria-expanded="${openSkill===i}">
          ${icon(openSkill===i?"chevron-down":"chevron-right",14)}${icon("file-text",16)}
          <span class="cut">${esc(s.name || "新 Skill")}</span></button>
          <input class="toggleSwitch" type="checkbox" role="switch" aria-label="启用 ${esc(s.name || "新 Skill")}" data-skill-toggle="${i}" ${s.enabled?"checked":""}></div>
        ${openSkill === i ? `<div class="skillEditor">
          <div class="configPair">${field("Skill 名称","skillName",s.name,"例如 接口验收",40)}
            ${field("目录名","skillSlug",s.slug,"例如 api-check",64)}</div>
          <code class="skillPath">${esc(skillDirectory(draft.name,p,s.slug))}</code>
          <label for="skillBody" class="field">SKILL.md · 技能指令</label>
          <textarea rows="6" id="skillBody" maxlength="30000" placeholder="用 Markdown 描述何时使用、执行步骤和交付要求…">${esc(s.body)}</textarea>
          <button type="button" class="danger" data-edit="removeSkill">${icon("trash-2",14)}移除 Skill</button>
          </div>` : ""}
      </section>`).join("") || `<button type="button" class="skillEmpty" data-edit="addSkill">${icon("wand-sparkles",22)}添加第一个 Skill</button>`}</div>`;
  }
  function paint(keep = false) {
    const box = $("#configBody"), top = keep ? box.scrollTop : 0;
    $("#configIdentity").innerHTML = identity();
    $("#configTabs").innerHTML = tabs.map(([key,text,symbol])=>configBtn(key,text,symbol,page===key)).join("");
    $("#profileTabs").innerHTML = configs.map((q,i)=>configBtn("profile:"+i,title(q),inProject(q)?"folder":"bot",p===q)).join("");
    const shared = page==="execution" || page==="mcp";
    $(".configAside").classList.toggle("agentWide",shared);
    $(".configDialog h2").textContent = shared && draft.name ? draft.name + " · " + (page==="mcp" ? "MCP" : "权限与执行") : id ? "编辑 Agent" : "创建 Agent";
    $("#configFoot").textContent = (shared ? "此 Agent 的所有工程" : title(p)) + " · 仅在浏览器中模拟保存";
    box.innerHTML = ({ basic: basicSettings, model: modelSettings, skills: skillSettings, mcp: () => mcpSelector(draft), execution: () => executionSettings(draft.execution,toggle) })[page]();
    box.scrollTop = top;
    $(".configDialog .error").textContent = "";
  }
  function warn(s) { $(".configDialog .error").textContent = s; }
  function problem(q, tab, message, i = -1) {
    p = q; page = tab; openSkill = i;
    paint();
    if (i >= 0) $(".skillEditor")?.scrollIntoView({block:"nearest"});
    return message;
  }
  function submitConfig() {
    draft.name = draft.name.trim();
    draft.role = draft.role.trim();
    if (!/^[\p{L}\p{N}_-]+$/u.test(draft.name) || draft.name === "林一")
      return problem(p,"basic","请填写有效名称，仅使用中文、字母、数字、下划线或短横线。");
    if (db.agents.some(a => a.id !== id && a.name.toLowerCase() === draft.name.toLowerCase()))
      return problem(p,"basic","名称已存在，请更换一个名称。");
    if (!draft.role) return problem(p,"basic","请填写职责。");
    const seen = new Set();
    for (const q of configs) {
      if (inProject(q) && !q.root?.trim()) return problem(q,"basic","请填写工程目录。");
      q.root = q.root.trim();
      const key = projectKey(q.root);
      if (seen.has(key)) return problem(q,"basic","已有相同作用范围的配置，请选择其他工程目录。");
      seen.add(key);
      if (!q.prompt.trim()) return problem(q,"basic","请填写系统提示词。");
      if (!modelOf(q)) return problem(q,"model","请选择可用的供应商和模型。");
      const used = new Set();
      for (const [i,s] of q.skills.entries()) {
        s.slug = s.slug.trim();
        s.name = s.name.trim();
        if (!s.name || !s.body.trim()) return problem(q,"skills","请填写 Skill 名称和技能指令。",i);
        if (!/^[\p{L}\p{N}_-]+$/u.test(s.slug)) return problem(q,"skills","目录名仅支持中文、字母、数字、下划线和短横线。",i);
        if (used.has(s.slug.toLowerCase())) return problem(q,"skills","同一个配置下的 Skill 目录名不能重复。",i);
        used.add(s.slug.toLowerCase());
      }
    }
    const excluded = groups.find(g=>!profileFor(draft,g.path));
    if (excluded) return problem(p,"basic","「" + excluded.name + "」仍在使用此 Agent。请保留全局配置或该群的项目配置。");
    if (pendingGroup && !profileFor(draft,pendingGroup.path)) return problem(p,"basic","目录需要与正在编辑的群工作区一致，或改为全局复用。");
    draft.profiles.sort((a,b)=>Number(!!a.root)-Number(!!b.root));
    draft.id = id || uid();
    syncAgentSummary(draft,db);
    if (original) Object.assign(original,draft);
    else db.agents.unshift(draft);
    save();
    if (pendingGroup) {
      pendingGroup.members.push(draft.id);
      pendingGroup.lead ||= draft.id;
      closeDialog();
      return;
    }
    modal.close();
    if (!id) { rosterQuery=""; rosterScope="all"; }
    render();
    toast(id ? "Agent 设置已更新" : "Agent 已创建");
  }
  function newRoot() {
    const here = pendingGroup ? pendingGroup.path : !library && current().path;
    return here && !configs.some(c=>projectKey(c.root) === projectKey(here)) ? here : null;
  }
  function pickTemplate(i) {
    if (i==="") return;
    const [name,role,prompt] = defaults[Number(i)];
    let copy = name, n = 1;
    while(db.agents.some(a=>a.name.toLowerCase()===copy.toLowerCase())) copy=name+(++n);
    Object.assign(draft,{name:copy,role,color:Number(i)});
    p.prompt=prompt;
    paint();
  }
  dialog(id ? "编辑 Agent" : "创建 Agent", `<div class="configLayout">
    <aside class="configAside">
      <div id="configIdentity"></div>
      <div class="configNav" id="configTabs"></div>
      <div class="scopeHeading">配置范围</div>
      <div class="configNav" id="profileTabs"></div>
      <button type="button" class="addConfig" data-edit="addConfig">${icon("plus",14)}添加项目配置</button>
    </aside><div id="configBody"></div>
    </div>`,id ? "保存设置" : pendingGroup ? "创建并加入" : "创建 Agent",submitConfig);
  modal.className="configDialog";
  const form = modal.querySelector("form");
  form.noValidate = true;
  form.querySelector("footer").insertAdjacentHTML("afterbegin",'<small id="configFoot" class="cut"></small>');
  paint();
  form.addEventListener("input", e => {
    const el=e.target;
    if (el.dataset.prop) (page==="execution" ? draft.execution : p)[el.dataset.prop]=el.checked;
    if (el.dataset.skillToggle != null) p.skills[Number(el.dataset.skillToggle)].enabled=el.checked;
    const skill=p.skills[openSkill];
    switch(el.id) {
      case "aname": draft.name=el.value; break;
      case "role": draft.role=el.value; break;
      case "prompt": p.prompt=el.value; break;
      case "projectRoot": p.root=el.value || null; break;
      case "tempRange":
        p.temperature=Number(el.value);
        $("#tempValue").textContent=p.temperature.toFixed(1);
        break;
      case "skillName":
        skill.name=el.value;
        $(".skillHead button[aria-expanded=true] span").textContent=skill.name || "新 Skill";
        $('.skillHead button[aria-expanded=true] + input').setAttribute("aria-label","启用 " + (skill.name || "新 Skill"));
        break;
      case "skillSlug":
        skill.slug=el.value;
        $(".skillPath").textContent=skillDirectory(draft.name,p,skill.slug);
        break;
      case "skillBody": skill.body=el.value; break;
    }
    if (el.id==="aname" || el.id==="role") $("#configIdentity").innerHTML=identity();
    if (el.id==="aname" || el.id==="projectRoot") $("#agentLocation").innerHTML=pathView();
    if (el.id==="projectRoot") {
      $('#profileTabs button[aria-pressed=true] span').textContent=title(p);
      $("#configFoot").textContent=title(p) + " · 仅在浏览器中模拟保存";
    }
  });
  form.addEventListener("change",e=>{
    const el=e.target;
    if (el.dataset.mcpId) {
      const serviceId = el.dataset.mcpId;
      draft.mcpIds = draft.mcpIds.filter(id=>id!==serviceId);
      if (el.checked) draft.mcpIds.push(serviceId);
      $("#mcpCount").textContent=mcpCount(draft);
      return;
    }
    if (el.dataset.rule) {
      draft.execution.rules[el.dataset.rule] = el.value;
      return;
    }
    if (el.id==="accessPreset") {
      draft.execution.access = el.value;
      paint(true);
      $("#accessPreset").focus({preventScroll:true});
    }
    if (el.id==="tpl") pickTemplate(el.value);
    if (el.id==="knownProject" && el.value) {
      p.root=el.value;
      paint(true);
    }
    if (el.id==="vendorPicker" || el.id==="model") {
      const v=db.providers.find(x=>x.id===$("#vendorPicker").value);
      const m=el.id==="model" ? v.models.find(x=>x.id===el.value) : v.models[0];
      configureLLM(p,v,m);
      paint(true);
    }
  });
  form.addEventListener("click", e => {
    const control=e.target.closest("[data-edit]");
    if(!control) return;
    const [key,arg]=control.dataset.edit.split(":");
    const i=Number(arg);
    if (tabs.some(t=>t[0]===key)) { page=key; paint(); return; }
    switch(key) {
      case "behavior": draft.execution.mode=arg; break;
      case "profile": p=configs[i]; openSkill=-1; break;
      case "color": draft.color=i; break;
      case "scope":
        if (arg==="global" && configs.some(c=>c!==p && !inProject(c))) return warn("已有全局配置，请在配置范围中切换。");
        p.root=arg==="global" ? "" : inProject(p) ? p.root : newRoot();
        break;
      case "addConfig":
        if (configs.some(c=>inProject(c) && !c.root?.trim())) return warn("请先填好已有配置的工程目录。");
        p={...JSON.parse(JSON.stringify(p)),root:newRoot()};
        configs.push(p);
        openSkill=-1; page="basic"; break;
      case "dropConfig":
        configs.splice(configs.indexOf(p),1);
        p=configs[0]; openSkill=-1; break;
      case "effort": p.effort=arg; break;
      case "resetParams": configureLLM(p,providerOf(p),modelOf(p)); break;
      case "skill": openSkill=openSkill===i?-1:i; break;
      case "addSkill":
        openSkill=p.skills.push({name:"",slug:"",body:"",enabled:true})-1;
        break;
      case "removeSkill": p.skills.splice(openSkill,1); openSkill=-1; break;
    }
    paint(!["addConfig","dropConfig","profile"].includes(key));
    if (key==="addSkill") $("#skillName").focus();
    if (key==="addConfig" || (key==="scope" && inProject(p))) {
      $("#projectRoot")?.select();
      $("#projectRoot")?.scrollIntoView({block:"nearest"});
      $('#profileTabs button[aria-pressed=true]')?.scrollIntoView({block:"nearest",inline:"nearest"});
    }
    if (key==="skill" && openSkill>=0) $(".skillEditor").scrollIntoView({block:"nearest"});
  });
}
