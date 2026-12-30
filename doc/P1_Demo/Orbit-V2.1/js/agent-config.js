// Local demo catalog. Controls follow the selected model's declared capabilities.
// These presets illustrate configuration, without promising any vendor's actual API support.
const effortLabels = ["低", "中", "高", "极高"];
function sampleProviders() {
  return [
    { id: "openai", name: "OpenAI", protocol: "OpenAI 兼容", endpoint: "https://openai.example/v1", env: "OPENAI_API_KEY", models: [
      { id: "o6", name: "GPT-6", code: "gpt-6", reasoning: true, temperature: true, fast: true, example: true },
      { id: "o41", name: "GPT-4.1", code: "gpt-4.1", temperature: true },
    ] },
    { id: "anthropic", name: "Anthropic", protocol: "Anthropic", endpoint: "https://anthropic.example/v1", env: "ANTHROPIC_API_KEY", models: [
      { id: "sonnet", name: "Claude Sonnet 4", code: "claude-sonnet-4", reasoning: true, temperature: true },
    ] },
    { id: "google", name: "Google", protocol: "Gemini", endpoint: "https://gemini.example/v1", env: "GEMINI_API_KEY", models: [
      { id: "gemini", name: "Gemini 2.5 Pro", code: "gemini-2.5-pro", reasoning: true, temperature: true },
    ] },
    { id: "deepseek", name: "DeepSeek", protocol: "OpenAI 兼容", endpoint: "https://deepseek.example/v1", env: "DEEPSEEK_API_KEY", models: [
      { id: "v3", name: "DeepSeek V3", code: "deepseek-v3", temperature: true },
    ] },
  ];
}
function projectKey(path) {
  const p = (path || "").trim().replaceAll("\\", "/").replace(/\/+$/, "");
  return /^[a-z]:/i.test(p) || p.startsWith("//") ? p.toLowerCase() : p || (path?.trim() ? "/" : "");
}
function directoryFor(name, p) {
  const dir = (p.root === null ? "工程目录" : p.root || "~").trim().replace(/[\\/]+$/, "");
  const path = dir + "/.orbit/agents/" + (name || "Agent");
  return dir.includes("\\") ? path.replaceAll("/", "\\") : path;
}
function skillDirectory(name, p, slug) {
  const base = directoryFor(name, p);
  return [base, "skills", slug || "my-skill", "SKILL.md"].join(base.includes("\\") ? "\\" : "/");
}
function profileFor(a, path) {
  const key = projectKey(path);
  return a?.profiles?.find(p => p.root && projectKey(p.root) === key)
    || a?.profiles?.find(p => !p.root);
}
function providerOf(p, state = db) {
  return state.providers.find(v => v.id === p?.providerId);
}
function modelOf(p, state = db) {
  return providerOf(p, state)?.models.find(m => m.id === p.modelId);
}
function configureLLM(p, provider, model, keep = false) {
  p.providerId = provider?.id || "";
  p.modelId = model?.id || "";
  if (model?.reasoning) p.effort = keep && effortLabels.includes(p.effort) ? p.effort : "中";
  else delete p.effort;
  if (model?.temperature) p.temperature = keep && Number.isFinite(p.temperature) ? p.temperature : 0.7;
  else delete p.temperature;
  if (model?.fast) p.fast = keep && !!p.fast;
  else delete p.fast;
}
function syncAgentSummary(a, state) {
  const p = a.profiles.find(c => !c.root) || a.profiles[0];
  a.model = modelOf(p, state)?.name || "未配置";
  a.prompt = p.prompt;
  a.useMemory = p.useMemory;
}
function setupLibrary(state) {
  state.providers ??= sampleProviders();
  state.mcpServers ??= sampleMcpServers();
  for (const a of state.agents) {
    a.execution ??= defaultExecution(a.id);
    if (!a.mcpIds) {
      // Flatten selections saved by the earlier prototype, including "all" at migration time.
      a.mcpIds = a.mcp?.all ? state.mcpServers.map(s=>s.id) : a.mcp?.ids ?? defaultMcp(a.id,state.mcpServers);
      delete a.mcp;
    }
    if (a.profiles?.length) continue;
    const vendor = state.providers.find(v => v.models.some(m => m.name === a.model)) || state.providers[0];
    const model = vendor.models.find(m => m.name === a.model) || vendor.models[0];
    const base = { root: "", prompt: a.prompt, useMemory: a.useMemory !== false, skills: [] };
    configureLLM(base, vendor, model);
    a.profiles = [base];
    if (a.id === "a0" && a.prompt === defaults[0][2]) {
      base.skills.push({ slug: "plan-review", name: "计划检查", enabled: true,
        body: "检查每个步骤的负责人、输入和预期输出。标出可并行项、前置条件和等待用户确认的事项。" });
    }
    const pet = state.groups.find(g => g.id === "potato-lab");
    if (a.id === "a6" && a.name === "Byte" && a.prompt === "负责 Python 服务、计时状态和接口联调，提交可复现的测量结果。" && pet?.path && pet.members.includes(a.id)) {
      const project = { ...base, root: pet.path, prompt: base.prompt + "\n专注 PyServer 计时服务，和 PyQt5 客户端对齐暂停及唤醒事件。",
        skills: [{ slug: "timer-check", name: "计时回归", enabled: true,
          body: "复测暂停 10 秒、休眠 60 秒、进入休息三个场景。\n记录预期和实际秒数。误差超过 1 秒时，附复现步骤并通知 Pico。" }] };
      const fast = state.providers.find(v => v.id === "openai")?.models.find(m => m.id === "o6");
      if (fast) configureLLM(project, state.providers.find(v => v.id === "openai"), fast);
      a.profiles.push(project);
    }
    syncAgentSummary(a, state);
  }
}
function configSummary(a, path) {
  const p = profileFor(a, path);
  if (!p) return "";
  const provider = providerOf(p), model = modelOf(p);
  const config = [provider?.name, model?.name, p.effort && "推理强度 " + p.effort,
    p.temperature != null && "温度 " + p.temperature, p.fast && "Fast"].filter(Boolean);
  const skills = p.skills.filter(s => s.enabled).map(s => s.name);
  return `<div class="configSummary">
    <div>${icon("settings-2",14)}<b>${p.root ? "项目配置" : "全局默认"}</b><span>${esc(config.join(" · "))}</span></div>
    <div>${icon("shield-check",14)}<span>${executionLabel(a)}</span></div>
    <div>${icon("workflow",14)}<b>MCP</b><span>${esc(availableMcp(a).map(s=>s.name).join("、") || "无可用服务")}</span></div>
    <div>${icon("folder",14)}<span>${esc(directoryFor(a.name,p))}</span></div>
    ${skills.length ? `<div>${icon("wand-sparkles",14)}<span>${esc(skills.join("、"))}</span></div>` : ""}
  </div>`;
}
