let libraryTab = "agents", vendorId = "", rosterQuery = "", rosterScope = "all";
function libraryTabs() {
  const tabBtn = (key,label,symbol) => `<button data-act="libraryTab:${key}" class="${libraryTab === key ? "active" : ""}"
    ${libraryTab === key ? 'aria-current="page"' : ""}>${icon(symbol,15)}${label}</button>`;
  return `<nav class="tabs" aria-label="Agent 管理页面">${tabBtn("agents","Agent 列表","bot")}${tabBtn("providers","模型供应商","panels-top-left")}${tabBtn("mcp","MCP","workflow")}</nav>`;
}
function providerMark(v) {
  const colors = { openai: "#172d2b", anthropic: "#bf6d50", google: "#4678d6", deepseek: "#495cce" };
  const color = Object.hasOwn(colors,v.id) ? colors[v.id] : "#6e6788";
  return `<span class="providerMark" style="background:${color}" aria-hidden="true">${esc(Array.from(v.name)[0].toUpperCase())}</span>`;
}
function catalogOption(value, title, selected) {
  return `<option value="${esc(value)}" ${selected ? "selected" : ""}>${esc(title)}</option>`;
}
function modelUse(v,m) {
  return db.agents.filter(a => a.profiles.some(p => p.providerId === v.id && (!m || p.modelId === m.id)));
}
function capabilities(m) {
  return [m.reasoning && "推理强度", m.temperature && "温度", m.fast && "Fast"].filter(Boolean);
}
function providerPage() {
  const selected = db.providers.find(v => v.id === vendorId) || db.providers[0];
  vendorId = selected.id;
  const row = (v) => `<button data-act="vendor:${v.id}" aria-pressed="${v === selected}">
    ${providerMark(v)}<span class="grow cut">${esc(v.name)}</span><small>${v.models.length}</small></button>`;
  const modelRow = (m) => {
    const users = modelUse(selected,m);
    return `<button class="modelRow" data-act="editLLM:${m.id}">
      <span class="grow"><b class="cut">${esc(m.name)}${m.example ? " · 示例" : ""}</b><small class="cut">${esc(m.code)}</small></span>
      <span class="modelFlags">${capabilities(m).map(k=>`<span>${k}</span>`).join("")}</span>
      <small title="${esc(users.map(a=>a.name).join("、"))}">${users.length} 个 Agent</small>${icon("sliders-horizontal",15)}</button>`;
  };
  return `<section class="vendorPage">
    <aside class="vendorMenu"><div class="between"><b>供应商 · ${db.providers.length}</b>${btn("newVendor","plus","新增供应商","icon")}</div>
      <div class="vendorItems">${db.providers.map(row).join("")}</div>
      ${action("newVendor","添加供应商","plus","outline")}</aside>
    <div class="vendorDetail"><div class="vendorInner">
      <div class="vendorTitle">${providerMark(selected)}
        <div class="grow"><h2 class="cut">${esc(selected.name)}</h2><small>${esc(selected.protocol)} · ${modelUse(selected).length} 个 Agent 使用</small></div>
        ${action("editVendor","编辑连接","square-pen","outline")}
      </div>
      <div class="connection">
        <div><span>接口地址</span><code>${esc(selected.endpoint)}</code></div>
        <div><span>密钥变量</span><code>${esc(selected.env || "无需密钥")}</code></div>
      </div>
      <div class="between vendorSubtitle"><h3>可用模型 <small>${selected.models.length}</small></h3>${action("addLLM","添加模型","plus","primary")}</div>
      <div class="modelRows">${selected.models.map(modelRow).join("")}</div>
      <p class="demoNote">${icon("circle-help",14)}参数由模型配置决定。此处仅演示接入流程，不发起请求，也不保存密钥值。</p>
    </div></div>
  </section>`;
}
const selectedVendor = () => db.providers.find(v => v.id === vendorId);
function modelFields(m) {
  return `<div class="configPair">${field("模型名称","llmName",m.name,"例如 Orbit Chat",54)}
    ${field("模型 ID","llmCode",m.code,"例如 orbit-chat",100)}</div>
    <b class="configLabel">支持的参数</b>
    <div class="capChecks">${[["reasoning","推理强度"],["temperature","温度"],["fast","Fast"]].map(([key,label]) =>
      `<label><input type="checkbox" name="${key}" ${m[key] ? "checked" : ""}>${label}</label>`).join("")}</div>
    <small>只勾选该模型支持的选项。Agent 切换模型时会自动调整可用参数。</small>`;
}
function readLLM(data, v, m) {
  const name = data.get("llmName").trim(), code = data.get("llmCode").trim();
  if (!name || !code) return "请填写模型名称和模型 ID";
  if (v.models.some(x => x !== m && (x.code === code || x.name.toLowerCase() === name.toLowerCase())))
    return "这个供应商已有同名或相同 ID 的模型";
  return { name, code, reasoning: data.has("reasoning"), temperature: data.has("temperature"), fast: data.has("fast") };
}
function persistVendor(id, message) {
  vendorId = id;
  modal.close();
  update();
  toast(message);
}
function vendorForm(v) {
  const initial = v || { name: "", protocol: "OpenAI 兼容", endpoint: "", env: "", models: [] };
  dialog(v ? "编辑供应商" : "添加供应商", `
    ${field("供应商名称","vendorName",initial.name,"例如 内部模型网关",40)}
    <label class="field" for="protocol">接口协议</label>
    <select name="protocol" id="protocol">${["OpenAI 兼容","Anthropic","Gemini","Ollama"].map(x=>catalogOption(x,x,x===initial.protocol)).join("")}</select>
    ${field("接口地址","endpoint",initial.endpoint,"https://gateway.example/v1",256)}
    <label class="field" for="envName">密钥环境变量名 <small>可选</small></label>
    <input id="envName" name="envName" maxlength="64" autocomplete="off" value="${esc(initial.env)}" placeholder="例如 ORBIT_API_KEY">
    <small>只填写环境变量名。请勿输入真实 API Key。</small>
    ${v ? "" : `<h3 class="modelSection">首个模型</h3>${modelFields({name:"",code:"",temperature:true})}`}
    ${v && !modelUse(v).length && db.providers.length > 1 ? action("removeVendor","移除供应商","trash-2","danger removeConfig") : ""}
    `, v ? "保存连接" : "添加供应商", data => {
      const name = data.get("vendorName").trim(), endpoint = data.get("endpoint").trim(), env = data.get("envName").trim();
      if (!name || db.providers.some(p=>p!==v && p.name.toLowerCase() === name.toLowerCase())) return "请输入不重复的供应商名称";
      let url;
      try { url = new URL(endpoint); } catch {}
      if (!url || !["http:","https:"].includes(url.protocol) || url.username || url.password || url.search || url.hash)
        return "请输入 HTTP 或 HTTPS 接口地址，不要包含账号、密钥或查询参数";
      if (env && !/^[A-Za-z_][A-Za-z_0-9]{0,63}$/.test(env)) return "请填写环境变量名，例如 ORBIT_API_KEY";
      if (!v) {
        const m = readLLM(data, initial);
        if (typeof m === "string") return m;
        initial.id = uid();
        initial.models.push({ id: uid(), ...m });
        db.providers.push(initial);
      }
      Object.assign(initial,{ name, protocol: data.get("protocol"), endpoint, env });
      persistVendor(initial.id,"供应商配置已保存");
    });
  modal.className = "vendorDialog";
}
function llmForm(id) {
  const v = selectedVendor(), existing = v.models.find(m=>m.id===id);
  const affected = existing ? modelUse(v,existing) : [];
  dialog(existing ? "编辑模型" : "添加模型", `<div class="row">${providerMark(v)}<b>${esc(v.name)}</b></div>
    ${modelFields(existing || { name: "", code: "", temperature: true })}
    ${affected.length ? `<p class="reason">${esc(affected.map(a=>a.name).join("、"))} 正在使用。关闭参数会同步移除对应的已存设置。</p>` : ""}
    ${existing && !affected.length && v.models.length>1 ? action("removeLLM:"+id,"移除模型","trash-2","danger removeConfig") : ""}`,
    existing ? "保存模型" : "添加模型", data => {
      const m = readLLM(data,v,existing);
      if (typeof m === "string") return m;
      if (existing) {
        Object.assign(existing,m);
        for (const a of affected) {
          for (const p of a.profiles) if (p.providerId === v.id && p.modelId === id) configureLLM(p,v,existing,true);
          syncAgentSummary(a,db);
        }
      } else v.models.push({id:uid(),...m});
      persistVendor(v.id,"模型配置已保存");
    });
  modal.className = "vendorDialog";
}
function removeCatalogEntry(id) {
  const v=selectedVendor(), m=id && v.models.find(x=>x.id===id);
  if (modelUse(v,m).length || (id ? !m || v.models.length === 1 : db.providers.length === 1)) return;
  dialog(m ? "移除模型" : "移除供应商",`<p>要移除「${esc((m || v).name)}」${m ? "" : "和它的模型配置"}吗？</p>`,"确认移除",()=>{
    if (m) v.models = v.models.filter(x=>x!==m);
    else db.providers = db.providers.filter(x=>x!==v);
    persistVendor(m ? v.id : db.providers[0].id, "已移除");
  });
}
