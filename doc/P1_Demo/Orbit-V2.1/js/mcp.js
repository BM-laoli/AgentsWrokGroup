// Offline service directory. Agent selections reference stable IDs, never commands or credentials.
function sampleMcpServers() {
  return [
    {id:"files",name:"项目文件",description:"检索工程目录和文件内容",transport:"stdio",target:"orbit-files-demo",args:"--workspace",env:"",enabled:true},
    {id:"github",name:"GitHub",description:"查看 Issue、提交和拉取请求",transport:"http",target:"https://github.example/mcp",env:"GITHUB_TOKEN",enabled:true},
    {id:"docs",name:"文档检索",description:"查询技术文档和接口说明",transport:"http",target:"https://docs.example/mcp",env:"",enabled:true},
    {id:"browser",name:"浏览器测试",description:"检查页面交互和布局",transport:"stdio",target:"orbit-browser-demo",args:"",env:"",enabled:true},
  ];
}
function defaultMcp(id,servers=[]) {
  const suggested = {a0:["files","github","docs","browser"],a1:["files"],a2:["docs"],a3:["docs","github"],a4:["files","browser"],a5:["browser"],a6:["files","github"]};
  return servers.filter(s=>suggested[id]?.includes(s.id)).map(s=>s.id);
}
const mcpAssigned = (a,s) => a.mcpIds.includes(s.id);
const availableMcp = a => db.mcpServers.filter(s=>s.enabled && mcpAssigned(a,s));
const mcpCount = a => availableMcp(a).length+" 项可用";
const mcpUsers = s => db.agents.filter(a=>mcpAssigned(a,s));
const transportName = s => s.transport==="http" ? "Streamable HTTP" : "Stdio";
function mcpMark(s) {
  const symbol = {files:"folder-open",github:"git-branch",docs:"book-marked",browser:"panels-top-left"}[s.id] || "workflow";
  return `<span class="mcpMark" data-symbol="${symbol}">${icon(symbol,17)}</span>`;
}
function mcpPage() {
  return `<section class="library mcpLibrary">
    <div class="libraryTools">
      <label class="agentSearch">${icon("search",15)}<input type="search" id="filter" placeholder="搜索 MCP 名称、描述或地址" aria-label="搜索 MCP"></label>
      ${action("addMcp","添加 MCP","plus","primary")}
    </div>
    <div class="mcpLine rosterHead"><span>MCP 服务 · ${db.mcpServers.length}</span><span class="mcpTransport">连接方式</span>
      <span>已关联</span><span>启用</span><span></span></div>
    <div id="mcpList"></div>
    <p class="demoNote">${icon("circle-help",15)}在 Agent 的「MCP」里勾选服务。停用后保留关联。仅模拟配置。</p>
  </section>`;
}
function bindMcp() {
  const search = $("#filter"), list = $("#mcpList");
  function draw() {
    const q=search.value.trim().toLowerCase();
    const rows=db.mcpServers.filter(s=>[s.name,s.target,s.description,transportName(s)].join(" ").toLowerCase().includes(q));
    list.innerHTML = rows.map(s=>{
      const members=mcpUsers(s);
      return `<div class="mcpLine ${s.enabled?"":"disabledService"}">
        <button class="mcpName" data-act="editMcp:${s.id}">${mcpMark(s)}
          <span class="grow"><b class="cut">${esc(s.name)}</b><small class="cut">${esc(s.description || transportName(s))}</small></span></button>
        <div class="mcpTransport"><span>${transportName(s)}</span><small class="cut" title="${esc(s.target)}">${esc(s.target)}</small></div>
        <button class="mcpMembers" data-act="mcpMembers:${s.id}" aria-label="${esc(s.name)} 关联 ${members.length} 个 Agent"
          title="${esc(members.map(a=>a.name).join("、") || "查看关联")}">
          <span class="stack">${members.slice(0,3).map(a=>bot(a.color,22)).join("")}</span>${members.length}${icon("chevron-right",13)}</button>
        <input class="toggleSwitch" type="checkbox" role="switch" aria-label="启用 ${esc(s.name)}" data-server="${s.id}" ${s.enabled?"checked":""}>
        ${btn("editMcp:"+s.id,"sliders-horizontal","编辑 "+esc(s.name),"icon",15)}</div>`;
    }).join("") || empty(q ? "没有匹配的服务" : "添加第一个 MCP 服务，供 Agent 选择","workflow");
  }
  search.oninput=draw;
  list.onchange=e=>{
    const s=db.mcpServers.find(x=>x.id===e.target.dataset.server);
    if (!s) return;
    s.enabled=e.target.checked;
    if (s.config && "enabled" in s.config) s.config.enabled=s.enabled;
    if (s.config && "disabled" in s.config) s.config.disabled=!s.enabled;
    save();
    draw();
    list.querySelector('[data-server="'+s.id+'"]')?.focus({preventScroll:true});
    toast(s.name+(s.enabled?" 已启用":" 已停用"));
  };
  draw();
}
function mcpMembers(s) {
  const assigned=mcpUsers(s);
  const members=[...assigned,...db.agents.filter(a=>!assigned.includes(a))];
  dialog("关联 Agent",`<div class="row">${mcpMark(s)}<b>${esc(s.name)}</b><small>已关联 ${assigned.length} 位${s.enabled?"":" · 服务已停用"}</small></div>
    <p class="reason">选择一个 Agent，调整它可以使用的 MCP 服务。</p>
    ${members.map(a=>`<button class="member" data-act="agentMcp:${a.id}">${bot(a.color,30)}
        <span class="grow cut">${esc(a.name)}</span><small>${mcpAssigned(a,s)?"已选择":"未选择"}</small>${icon("chevron-right",15)}</button>`).join("")}`);
}
function mcpSelector(a) {
  return `<div class="configTitle"><h3>MCP 服务</h3><small id="mcpCount">${mcpCount(a)}</small></div>
    <div class="mcpOptions">${db.mcpServers.map(s=>`<label class="mcpOption ${s.enabled?"":"disabledService"}">
      ${mcpMark(s)}<span class="grow"><b class="cut">${esc(s.name)}</b><small class="cut">${esc(s.description || s.target)}</small></span>
      <small>${s.enabled?transportName(s):"已停用"}</small>
      <input type="checkbox" data-mcp-id="${s.id}" aria-label="${esc(s.name)}" ${mcpAssigned(a,s)?"checked":""} ${s.enabled?"":"disabled"}>
    </label>`).join("") || '<p class="reason">在「Agent 管理 → MCP」中添加服务后，即可在这里选择。</p>'}</div>`;
}
// Use the server name as the JSON key. Keep provider-specific fields on round trips.
function mcpConfig(s) {
  if (s.config) return s.config;
  const config = s.transport==="http" ? {url:s.target} : {command:s.target,args:s.args?.split("\n") || []};
  if (s.description) config.description=s.description;
  if (s.env) {
    const variable="$"+"{"+s.env+"}";
    if (s.transport==="http") config.headers={Authorization:"Bearer "+variable};
    else config.env={[s.env]:variable};
  }
  return config;
}
function parseMcpJson(raw,server) {
  const value=JSON.parse(raw);
  const record=x=>x && typeof x==="object" && !Array.isArray(x);
  if (!record(value)) throw Error("配置需要是 JSON 对象。");
  let map=value.mcpServers ?? value;
  if (!value.mcpServers && ("url" in value || "command" in value)) {
    const {name=server?.name,...config}=value;
    if (!name) throw Error("请提供服务名称 name，或将配置放在 mcpServers 下。");
    map={ [name]:config };
  }
  if (!record(map) || !Object.keys(map).length) throw Error("请在 mcpServers 中填写服务名称与配置。");
  if (server && Object.keys(map).length!==1) throw Error("编辑时请保留一个服务。可通过「添加 MCP」批量添加。");
  const names=new Set(db.mcpServers.filter(s=>s!==server).map(s=>s.name.toLowerCase()));
  return Object.entries(map).map(([key,config])=>{
    const name=key.trim();
    if (!name || names.has(name.toLowerCase())) throw Error("服务名称为空或重复，请检查 "+key+"。");
    names.add(name.toLowerCase());
    if (!record(config)) throw Error("「"+name+"」的配置需要是 JSON 对象。");
    const remote=typeof config.url==="string" && config.url.trim();
    const local=typeof config.command==="string" && config.command.trim();
    if (!!remote===!!local) throw Error("「"+name+"」需要填写 url 或 command，二选一。");
    if (local && config.args!=null && !Array.isArray(config.args)) throw Error("「"+name+"」的 args 应为数组。");
    if (remote && !/^https?:\/\/[^\s]+$/i.test(remote)) throw Error("「"+name+"」需要 HTTP 或 HTTPS 服务地址。");
    const enabled=typeof config.enabled==="boolean"?config.enabled:
      typeof config.disabled==="boolean"?!config.disabled:server?.enabled ?? true;
    return {id:server?.id || uid(),name,config,enabled,transport:remote?"http":"stdio",
      target:remote || local,description:typeof config.description==="string"?config.description:""};
  });
}
// Some engines omit the offset for an unexpected token. Walk only the invalid
// input to locate the first misplaced token. JSON.parse still decides validity.
function mcpJsonOffset(raw,error) {
  const position=error.message.match(/position (\d+)/i);
  if (position) return Number(position[1]);
  const token=/\s+|"(?:[^"\\\u0000-\u001f]|\\(?:["\\\/bfnrt]|u[\da-fA-F]{4}))*"|-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null|[{}\[\],:]/y;
  const states=["value"];
  let i=0;
  while (i<raw.length) {
    const part=token.exec(raw)?.[0];
    if (!part) break;
    const expected=states.at(-1);
    if (!part.trim()) { i=token.lastIndex; continue; }
    if (part==="}" && (expected==="object" || expected==="}")) states.pop();
    else if (part==="]" && (expected==="array" || expected==="]")) states.pop();
    else if (expected==="object" || expected==="key") {
      if (!part.startsWith('"')) break;
      states.splice(-1,1,"}","value",":");
    } else if (expected===":" && part===":") states.pop();
    else if (part==="," && expected==="}") states[states.length-1]="key";
    else if (part==="," && expected==="]") states.push("value");
    else if (expected==="value" || expected==="array") {
      if (expected==="array") states[states.length-1]="]";
      else states.pop();
      if (part==="{") states.push("object");
      else if (part==="[") states.push("array");
      else if (["}","]",",",":"].includes(part)) break;
    } else break;
    i=token.lastIndex;
  }
  return i;
}
function mcpForm(server) {
  const map=server ? {[server.name]:mcpConfig(server)} : {"my-server":{url:"https://example.com/mcp"}};
  const source=JSON.stringify({mcpServers:map},null,2);
  dialog(server?"编辑 MCP":"添加 MCP",`<div class="jsonBox">
      <div class="jsonTools"><label for="mcpJson">JSON</label>
        <button type="button" class="textBtn" id="formatJson">${icon("list-checks",14)}格式化</button></div>
      <div class="jsonArea"><pre aria-hidden="true"></pre>
        <textarea id="mcpJson" name="json" spellcheck="false" autocomplete="off" autocapitalize="off" wrap="off" autofocus>${esc(source)}</textarea>
      </div></div>
      <p class="demoNote">${icon("circle-help",14)}仅在浏览器中保存。请用环境变量代替真实密钥。</p>`,
    server?"保存设置":"添加 MCP",()=>{
      let entries;
      try { entries=parseMcpJson(input.value,server); }
      catch(error) { return describeError(error); }
      if (server) db.mcpServers[db.mcpServers.indexOf(server)]=entries[0];
      else db.mcpServers.push(...entries);
      modal.close();
      update();
      toast(server?"MCP 设置已保存":"已添加 "+entries.length+" 个 MCP 服务");
    });
  modal.className="mcpDialog";
  if (server) modal.querySelector("footer").insertAdjacentHTML("afterbegin",action("removeMcp:"+server.id,"移除 MCP","trash-2","danger"));
  const input=$("#mcpJson"), lines=$(".jsonArea pre"), errorBox=$(".mcpDialog .error");
  function describeError(error) {
    if (!(error instanceof SyntaxError)) return error.message;
    const offset=mcpJsonOffset(input.value,error);
    const before=input.value.slice(0,offset).split("\n");
    input.focus();
    input.setSelectionRange(offset,offset+1);
    input.scrollTop=Math.max(0,(before.length-3)*22);
    return "JSON 格式有误，请检查第 "+before.length+" 行，第 "+(before.at(-1).length+1)+" 列。";
  }
  function refresh() {
    errorBox.textContent="";
    const count=input.value.split("\n").length;
    lines.textContent=Array.from({length:count},(_,i)=>i+1).join("\n");
    lines.scrollTop=input.scrollTop;
  }
  input.oninput=refresh;
  input.onscroll=()=>{lines.scrollTop=input.scrollTop;};
  $("#formatJson").onclick=()=>{
    try { input.value=JSON.stringify(JSON.parse(input.value),null,2); refresh(); }
    catch(error) { errorBox.textContent=describeError(error); }
  };
  refresh();
  if (!server) input.select();
}
function removeMcp(s) {
  dialog("移除 MCP",`<p>将移除「${esc(s.name)}」的配置及其与 ${mcpUsers(s).length} 位 Agent 的关联。其他服务不受影响。</p>`,"确认移除",()=>{
    db.mcpServers=db.mcpServers.filter(x=>x!==s);
    for (const a of db.agents) a.mcpIds=a.mcpIds.filter(id=>id!==s.id);
    modal.close();
    update();
    toast("已移除 MCP");
  });
}
