const $ = selector => document.querySelector(selector);
const taskStates = {
  queued: "排队", running: "执行中", stopping: "停止中", waiting_lock: "等待文件锁",
  waiting_reply: "等待回复", waiting_dependency: "等待依赖", backoff: "等待重试",
};
const members = {
  Atlas: ["主 Agent", "#e9e8ff", "#7778ee", "#383b97", "M18 19V12h12v7M34 19V9h12v10"],
  Pico: ["计时测试", "#ffefbe", "#f1b932", "#996515", "M17 22 13 7 26 14 33 4 41 14 53 9 48 24"],
  Byte: ["计时开发", "#eadfff", "#a67df1", "#6936ab", "M28 20 37 6H24L17 24M40 20 49 6H39L30 24"],
  林一: ["我"],
};
function avatar(name) {
  if (name === "林一") return '<svg class="avatar" aria-hidden="true"><use href="#user"/></svg>';
  const [, bg, main, dark, hat] = members[name] ?? members.Byte;
  return `<svg class="avatar" viewBox="0 0 64 64" aria-hidden="true">
    <rect width="64" height="64" rx="21" fill="${bg}"/>
    <g fill="${main}"><path d="${hat}"/><rect x="7" y="17" rx="16" width="50" height="39"/></g>
    <rect x="13" y="26" width="38" height="23" rx="11" fill="${dark}"/>
    <path d="M25 34v6m14-6v6" stroke="white" stroke-linecap="round" stroke-width="5"/></svg>`;
}
function add(tag, parent, value, css = "") {
  const node = document.createElement(tag);
  node.className = css;
  node.textContent = value;
  parent.append(node);
  return node;
}

class AgentRoster extends HTMLElement {
  connectedCallback() {
    for (const [name, [role]] of Object.entries(members)) {
      const row = add(name === "林一" ? "div" : "button", this, "", "member");
      row.dataset.name = name;
      row.innerHTML = avatar(name);
      const label = add("div", row, name);
      add("small", label, role);
      add("span", row, name === "林一" ? "群主" : "@");
      if (name === "林一") continue;
      row.title = `在群里 @${name}`;
      row.onclick = () => this.dispatchEvent(new CustomEvent("mention", {detail: name, bubbles: true}));
    }
  }
  active(tasks) {
    for (const row of this.querySelectorAll("button")) {
      const jobs = tasks.filter(t => t.agent === row.dataset.name);
      const counts = {};
      for (const job of jobs) counts[job.state] = (counts[job.state] || 0) + 1;
      row.classList.toggle("active", jobs.length > 0);
      row.querySelector("span").textContent = jobs.length
        ? Object.entries(counts).map(([state, n]) => n + " " + (taskStates[state] || state)).join(" · ") : "@";
    }
  }
}
customElements.define("agent-roster", AgentRoster);

class OrbitMessage extends HTMLElement {
  set message({agent, text, number}) {
    const mine = agent === "林一";
    this.classList.toggle("mine", mine);
    this.innerHTML = avatar(agent);
    const box = add("div", this, "");
    if (!mine || number) {
      const title = add("div", box, mine ? "" : agent, "name");
      if (agent === "Atlas") add("small", title, "主 Agent");
      if (number) add("small", title, "T" + number);
    }
    const copy = add("div", box, "", "bubble");
    const split = text.indexOf(" ");
    add("b", copy, text.slice(0, split));
    copy.append(text.slice(split));
  }
}
customElements.define("orbit-message", OrbitMessage);

async function* readEvents(response) {
  if (!response.ok) throw new Error((await response.json()).message);
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let tail = "";
  for (;;) {
    const {value, done} = await reader.read();
    if (done) throw new Error("连接中断，任务可能仍在后台执行，请刷新查看。");
    const lines = (tail + value).split("\n");
    tail = lines.pop();
    for (const line of lines) {
      const event = JSON.parse(line);
      if (event.type === "done") return;
      yield event;
    }
  }
}

async function api(path, payload) {
  const res = await fetch("/api/" + path, payload ? {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload)
  } : {});
  const data = await res.json();
  if (!res.ok) throw Object.assign(new Error(data.message), {retryable: data.retryable});
  return data;
}
const explain = e => e instanceof TypeError ? "服务未连接，请检查本机服务。" : e.message;

class ModelSettings extends HTMLElement {
  connectedCallback() {
    const form = $("#config");
    this.dialog = this.querySelector("dialog");
    this.fields = form.elements;
    $("#settings").onclick = () => this.open();
    $("#dismiss").onclick = () => { form.reset(); this.dialog.close(); };
    this.dialog.oncancel = () => form.reset();
    form.oninput = () => {
      $("#feedback").textContent = "";
      this.fields.api_key.required = !this.current.has_key ||
        this.fields.base_url.value.trim().replace(/\/+$/, "") !== this.current.base_url;
      this.fields.api_key.placeholder = this.fields.api_key.required ? "粘贴 API Key" : "已配置，留空沿用当前密钥";
    };
    form.onsubmit = e => { e.preventDefault(); this.submit("config"); };
    $("#probe").onclick = () => this.submit("test");
    $("#remove").onclick = () => {
      if (confirm("清除保存在本机的模型配置和密钥？已有对话将保留。")) this.submit("clear-config");
    };
  }
  open() {
    if (!this.current) return;
    const {base_url, model, key_saved, has_key} = this.current;
    this.fields.base_url.value = base_url;
    this.fields.model.value = model;
    this.fields.api_key.value = "";
    $("#privacy").textContent = key_saved ? "密钥已由 Windows 加密后保存在本机。" :
      has_key ? "密钥仅本次服务运行有效，重启后需重新填写。" : "Windows 会加密保存密钥。加密不可用时，密钥仅留在本次服务内存。";
    const locked = Boolean(this.current.read_only);
    for (const field of this.querySelectorAll("input")) field.readOnly = locked;
    $("#remove").hidden = locked || !base_url;
    $("#save").hidden = locked;
    if (locked) $("#privacy").textContent = "本次启动只读加载了独立的模型配置，聊天与工程使用研究版副本。";
    $("#config").oninput();
    this.dialog.showModal();
  }
  async submit(action) {
    const form = $("#config");
    if (this.pending || (action !== "clear-config" && !form.reportValidity())) return;
    const body = action === "clear-config" ? {} : Object.fromEntries(new FormData(form));
    const feedback = $("#feedback");
    feedback.className = "";
    feedback.textContent = action === "test" ? "正在通过 Pi 测试连接…" : "正在更新…";
    this.pending = true;
    for (const el of form.elements) el.disabled = true;
    this.dialog.oncancel = e => e.preventDefault();
    try {
      const data = await api(action, body);
      if (action === "test") {
        feedback.textContent = "连接成功，模型已按要求回复。";
        feedback.className = "success";
      } else {
        $("orbit-room").configure(data);
        form.reset();
        this.dialog.close();
      }
    } catch (e) {
      feedback.textContent = explain(e);
      feedback.className = "failure";
    } finally {
      this.pending = false;
      this.dialog.oncancel = () => form.reset();
      for (const el of form.elements) el.disabled = false;
    }
  }
}
customElements.define("model-settings", ModelSettings);

class OrbitRoom extends HTMLElement {
  async connectedCallback() {
    this.addEventListener("mention", e => {
      $("#at").value = e.detail;
      this.composerMode();
      $("#body").focus();
    });
    $("#clear").onclick = () => this.load("");
    $("#history").onchange = e => this.load(e.target.value);
    $("#at").onchange = () => this.composerMode();
    $("#composer").onkeydown = e => {
      if (e.target.tagName !== "TEXTAREA") return;
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        if (!$("#send").disabled) $("#composer").requestSubmit();
      }
    };
    $("#composer").onsubmit = e => { e.preventDefault(); this.send(); };
    try {
      const status = await this.refresh();
      await this.load(status.sessions[0]?.id || "");
    } catch {
      $("#mode").textContent = "服务未连接";
      this.error("请启动新版服务并刷新页面。");
    }
  }
  composerMode() {
    const team = $("#at").value === "team";
    $("#team").hidden = !team;
    $("#body").placeholder = team ? "Byte 的独立任务，例如设计计时方案" : "输入消息，或在开头 @ 一位成员";
    if (this.ready) $("#hint").textContent = team ? "每个分支及汇总各有 18 次调用预算" : "每项最多 18 次模型调用";
  }
  configure(config) {
    $("model-settings").current = config;
    this.ready = config.has_key;
    $("#mode").textContent = this.ready ? (config.read_only ? "只读 · " : "") + config.model : "尚未配置";
    $("#mode").className = this.ready ? "online" : "";
    $("#mode").title = config.base_url;
    $("#hint").textContent = !this.ready ? "先填写 Base URL、API Key 和模型 ID" :
      (config.key_saved ? "每次发送创建独立任务 · 每项最多 18 次模型调用" : "密钥仅本次有效 · 每项最多 18 次模型调用");
    $("#notice").hidden = true;
    if ($("#at").value === "team") this.composerMode();
    this.sync();
  }
  async refresh() {
    const status = await api("status");
    this.legacy = !status.multi_task;
    if (status.collaboration && !$("#at option[value=team]"))
      add("option", $("#at"), "Byte + Pico").value = "team";
    this.sessions = status.sessions;
    $("#project").textContent = status.workspace;
    $("#copyPath").onclick = async () => {
      try {
        await navigator.clipboard.writeText(status.workspace);
        $("#copyPath").textContent = "已复制";
        setTimeout(() => $("#copyPath").textContent = "复制路径", 1600);
      } catch { this.error("请直接选择右侧的工程路径复制。"); }
    };
    this.configure(status.config);
    const history = $("#history");
    history.replaceChildren();
    add("option", history, "新对话").value = "";
    for (const item of this.sessions) add("option", history, item.title).value = item.id;
    history.value = this.thread || "";
    return status;
  }
  async load(id) {
    this.controller?.abort();
    this.thread = $("#history").value = id;
    $("#messages").replaceChildren();
    $("#notice").hidden = true;
    $("#empty").hidden = false;
    $("#composer").reset();
    this.composerMode();
    this.resetTrace();
    this.lastSeq = 0;
    this.retryRequest = null;
    this.loading = false;
    this.renderTasks([]);
    if (id) await (this.legacy ? this.legacyStream() : this.follow());
  }
  sync() {
    const locked = this.loading || (this.legacy && this.busy);
    $("#settings").disabled = !!(this.busy || this.loading);
    $("#clear").disabled = this.loading || !this.thread;
    $("#history").disabled = this.loading || !this.sessions?.length;
    $(".history").hidden = !this.sessions?.length;
    $("#send").disabled = !!this.loading;
    $("#send span").textContent = this.ready ? "发送" : "配置模型";
    $("#send svg").toggleAttribute("hidden", !this.ready);
    for (const el of this.querySelectorAll("#composer select, #composer textarea, #composer input, button.member"))
      el.disabled = !!locked;
    if (this.legacy) {
      $("#send").disabled = !!locked;
      $("#hint").textContent = "当前服务为旧版 · 每个会话同时执行一项任务";
    }
  }
  renderTasks(tasks) {
    this.busy = tasks.length > 0;
    $("agent-roster").active(tasks);
    const panel = $("#progress");
    panel.hidden = !this.busy;
    panel.replaceChildren();
    const plans = new Set();
    for (const task of tasks) {
      if (task.plan_id && !plans.has(task.plan_id)) {
        plans.add(task.plan_id);
        const cancel = add("button", panel, "停止整组分工 · " + task.plan_id.slice(0, 6), "plan-stop");
        cancel.onclick = async () => {
          cancel.disabled = true;
          try { await api("stop", {request_id: task.plan_id, plan: true}); }
          catch (e) { cancel.disabled = false; this.error(explain(e)); }
        };
      }
      const row = add("div", panel, "", "task-row " + task.state);
      const state = taskStates[task.state] || task.state;
      add("b", row, "T" + task.number);
      add("span", row, (task.plan_id ? task.plan_id.slice(0, 6) + " · " : "") + task.title).title = task.title;
      add("small", row, task.agent + " · " + state);
      const stop = add("button", row, "停止");
      stop.setAttribute("aria-label", "停止任务 T" + task.number);
      stop.disabled = task.state === "stopping";
      stop.onclick = async () => {
        stop.disabled = true;
        try { await api("stop", {request_id: task.task_id}); }
        catch (e) { stop.disabled = false; this.error(explain(e)); }
      };
    }
    this.sync();
  }
  resetTrace() {
    this.skills = new Set();
    $("#skillNames").textContent = "";
    this.counters = {skill: 0, mcp: 0, decision: 0};
    $("#skillCount").textContent = $("#mcpCount").textContent = "未调用";
    $("#count").textContent = "Pi · 0 次决策";
    $("#trace").replaceChildren();
  }
  error(message) {
    $("#notice").hidden = false;
    $("#notice").textContent = message;
  }
  handle(event) {
    const {type, agent} = event;
    if (type === "tasks") return this.renderTasks(event.active);
    if (!event.seq || event.seq <= this.lastSeq) return;
    const prefix = event.number ? "T" + event.number + " · " : "";
    if (type === "message") {
      $("#empty").hidden = true;
      const row = document.createElement("orbit-message");
      row.message = event;
      $("#messages").append(row);
    } else if (type === "plan") {
      const state = {waiting: "分支执行中", done: "分工完成", blocked: "分工受阻", cancelled: "已取消分工", review: "等待复核"};
      add("div", $("#messages"), event.plan_id.slice(0, 6) + " · " + (state[event.state] || event.state)
        + (event.detail ? " · " + event.detail : ""), "measurement" + (event.state === "blocked" ? " warn" : ""));
    } else if (type === "assignment") {
      add("div", $("#trace"), prefix + (event.plan_id?.slice(0, 6) ?? event.parent) + " · 分派给 " + event.node_id, "step");
      if (event.sources?.length) {
        add("div", $("#messages"), prefix + event.node_id + " 已收到 " + event.sources.join("、") + " 的结果", "measurement");
      }
    } else if (type === "release_ready") {
      add("div", $("#messages"), prefix + event.path + " · 已通过验收，可发布版本 " + event.revision, "measurement");
    } else if (type === "late_report") {
      add("div", $("#trace"), prefix + "已忽略过期验收回执 · " + event.call_id, "step");
    } else if (type === "error" || type === "blocked") {
      add("div", $("#messages"), prefix + event.message, "measurement warn");
    } else if (type === "decision") {
      $("#count").textContent = "Pi · " + (++this.counters.decision) + " 次决策";
      const target = event.action === "dispatch" ? "并行派单 " + event.to.join("、") :
        event.to === "project" ? "工程工具" : event.to === "mcp" ? "调用 MCP" : "@" + event.to;
      const row = add("div", $("#trace"), prefix + agent + "  " + target, "step");
      add("code", row, event.action === "message" ? "消息" : event.action);
    } else if (type === "engineering") {
      const failed = event.error || event.exit_code;
      const action = event.name === "run_tests" ? (failed ? "快照测试失败" : "快照测试通过") :
        (event.name === "read_file" ? "读取文件" : "修改文件");
      const wait = {waiting_read: "等待读取文件", waiting_write: "等待写入文件"}[event.state];
      const note = prefix + agent + " · " + (event.error || wait || action) + "  " + (event.revision || "");
      const line = add(event.output ? "details" : "div", $("#messages"), event.output ? "" : note, "measurement" + (failed ? " warn" : ""));
      if (event.output) {
        add("summary", line, note);
        add("pre", line, event.output);
      }
    } else if (type === "file") {
      add("div", $("#messages"), prefix + agent + " 已写入 " + event.path + " · " + event.lines + " 行 · " + event.bytes + " 字节", "measurement");
      add("code", $("#trace"), event.path);
    } else if (type === "skill" || type === "mcp") {
      $("#" + type + "Count").textContent = ++this.counters[type] + " 次";
      if (type === "skill") $("#skillNames").textContent = [...this.skills.add(event.name)].join(", ");
      if (type === "mcp") {
        const data = add("details", $("#trace"), "", event.driftSeconds > 1 ? "warn" : "");
        add("summary", data, prefix + "误差 " + event.driftSeconds + " 秒");
        add("code", data, "measure(" + event.slept + ", " + event.elapsed + ")");
        add("div", $("#messages"), prefix + agent + " · MCP 实测误差 " + event.driftSeconds + " 秒",
            "measurement" + (event.driftSeconds > 1 ? " warn" : ""));
      }
    }
    this.lastSeq = event.seq;
    $("#trace").scrollTop = $("#trace").scrollHeight;
    $("#stream").scrollTop = $("#stream").scrollHeight;
  }
  async send() {
    if (this.loading) return;
    if (!this.ready) return $("model-settings").open();
    const team = $("#at").value === "team";
    const input = $("#body").value.trim();
    const text = team ? input : input.replace(/^[@＠](Atlas|Pico|Byte)(?=\s|[，,。]|$)[，,。]?\s*/i,
      (_, name) => {
        $("#at").value = Object.keys(members).find(n => n.toLowerCase() === name.toLowerCase());
        return "";
      });
    if (team && (!text || !$("#picoWork").value.trim())) return this.error("请分别填写 Byte 和 Pico 的任务。");
    if (!team && (!text || /^[@＠]/.test(text))) return this.error("请在开头点名一位群成员，并输入消息。");
    const payload = {thread: this.thread, request_id: crypto.randomUUID().replaceAll("-", "")};
    if (team) {
      payload.targets = {Byte: text, Pico: $("#picoWork").value.trim()};
      if ($("#join").checked) payload.join = "Atlas";
    } else Object.assign(payload, {at: $("#at").value, text});
    if (this.legacy) return this.legacyStream(payload);
    this.loading = true;
    this.sync();
    $("#notice").hidden = true;
    try {
      // A lost acknowledgement may have followed a successful commit.
      // Retain the ID for an unchanged retry, never for a new user message.
      const signature = JSON.stringify({...payload, request_id: undefined});
      if (this.retryRequest?.signature === signature) payload.request_id = this.retryRequest.id;
      this.retryRequest = {signature, id: payload.request_id};
      const ack = await api(team ? "dispatch" : "submit", payload);
      this.retryRequest = null;
      this.thread = ack.thread;
      $("#body").value = "";
      if (team) {
        $("#picoWork").value = "";
        $("#at").value = payload.join || "Atlas";
        this.composerMode();
      }
      this.follow();
      if (!payload.thread) await this.refresh();
    } catch (e) {
      this.error(explain(e));
    } finally {
      this.loading = false;
      this.sync();
      $("#body").focus();
    }
  }
  async follow() {
    this.controller?.abort();
    const controller = this.controller = new AbortController();
    for (let attempt = 0; !controller.signal.aborted; attempt++) {
      try {
        const response = await fetch("/api/watch/" + this.thread + "?after=" + this.lastSeq, {signal: controller.signal});
        for await (const event of readEvents(response)) {
          if (controller.signal.aborted) return;
          this.handle(event);
        }
        return;
      } catch (e) {
        if (controller.signal.aborted) return;
        if (attempt >= 3) return this.error(explain(e));
        await new Promise(resolve => setTimeout(resolve, 500 * 2 ** attempt));
      }
    }
  }
  // An already-running P2 server serves the new JS before its Python process restarts.
  async legacyStream(payload) {
    this.controller?.abort();
    const controller = this.controller = new AbortController();
    const {signal} = controller;
    this.loading = true;
    this.sync();
    try {
      const response = payload ? await fetch("/api/run", {
        signal, method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload),
      }) : await fetch("/api/watch/" + this.thread, {signal});
      let key;
      for await (const event of readEvents(response)) {
        if (signal.aborted) return;
        if (event.type === "thread") {
          this.thread = event.id;
          key = event.request_id;
          if (payload) $("#body").value = "";
          if (payload && !payload.thread) await this.refresh();
        } else if (event.type === "busy") {
          this.loading = false;
          this.renderTasks([{...event, number: 1, task_id: key, title: "当前任务"}]);
        } else {
          this.handle({...event, seq: this.lastSeq + 1});
        }
      }
    } catch (e) {
      if (!signal.aborted) this.error(explain(e));
    } finally {
      if (!signal.aborted) {
        this.loading = false;
        this.renderTasks([]);
      }
    }
  }
}
customElements.define("orbit-room", OrbitRoom);
