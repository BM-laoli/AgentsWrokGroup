// Visual projection of the ordinary task model. No separate workflow state.
const flowCanvas = (() => {
  const W = 734, boxH = 124, rowH = 162;
  const symbols = { running: "circle-dot", done: "circle-check", review: "user-round-check", paused: "pause", cancelled: "x", asking: "message-circle" };
  const captions = { queued: "排队中", possible: "待选择", bypassed: "未经过", done: "已完成", ready: "待汇合", future: "待流转" };
  const stateText = (state) => captions[state] || phases[state];
  const status = (state) => `<span class="fgStatus" data-state="${state}">${icon(symbols[state] || "clock-3", 13)}${stateText(state)}</span>`;
  const who = (id) => `<span class="fgActor">${id === "me" ? me(18) : bot(agent(id).color, 18)}<span class="cut">${esc(nameOf(id))}</span></span>`;
  const summary = (s) => String(s || "").split("\n")[0];
  // The canvas names the handoff. Opening a step shows its actual brief or result.
  const handoff = new Map([
    ["确定同步范围", "跨端同步范围说明"], ["设计同步接口", "增量拉取接口定义"],
    ["补写重连策略", "断线续传与去重策略"], ["核对验收用例", "验收用例核对结果"],
    ["调研移动端布局", "窄屏布局观察记录"], ["整理截图标注", "界面标注图"],
    ["对比深色模式", "深色模式对比结论"], ["对比消息提醒", "消息提醒差异"],
    ["测试长列表滚动", "滚动稳定性测试记录"],
    ["确定设计范围", "设计范围说明"], ["定义模块与接口", "模块与接口定义"],
    ["补充异常处理", "异常处理方案"],
  ]);
  const label = (a, b) => `<span class="fgDatum"><span>${a}</span><span class="cut" title="${esc(b)}">${esc(summary(b))}</span></span>`;
  const port = (n, edge) => edge === "top" ? [n.x, n.y]
    : edge === "bottom" ? [n.x, n.y + n.h]
    : [n.x + (edge === "left" ? -1 : 1) * n.w / 2, n.y + n.h / 2];
  const colors = { taken: "#32a17f", future: "#a7afbe", current: "#199670", history: "#9984bd" };
  const signal = (n) => n.state === "done" ? "taken"
    : ["running", "review", "asking", "paused"].includes(n.state) ? "current" : "future";

  // Round the corners of orthogonal links, keeping arrowheads perpendicular to nodes.
  function path(points) {
    const toward = ([x, y], [u, v]) => [x + Math.sign(u - x) * Math.min(9, Math.abs(u - x) / 2),
      y + Math.sign(v - y) * Math.min(9, Math.abs(v - y) / 2)];
    let d = "M" + points[0];
    for (let i = 1; i < points.length - 1; i++) {
      const p = points[i];
      d += " L" + toward(p, points[i-1]) + " Q" + p + " " + toward(p, points[i+1]);
    }
    return d + " L" + points.at(-1);
  }

  function build(t) {
    const nodes = [], links = [], tags = [], joins = [];
    const jobs = workOf(t);
    const allDone = t.steps?.every((s) => s.done);
    const cancelled = t.state === "cancelled";
    const group = t.layout === "parallel";
    const workState = t.state==="planning" ? "planning" : t.state === "running" || t.state === "paused" ? t.state :
      cancelled && !last(t) ? "cancelled" : "done";
    const version = last(t) ? fileName(t) : t.title + " · 初稿";
    const trigger = [t.goal, t.source, ...(t.feedback || [])].filter(Boolean).join("\n");
    const user = t.mode === "manual" ? "me" : t.lead;
    const author = t.owner;
    let width = W, y = 22;
    const add = (data) => {
      const n = { key: nodes.length, w: 278, h: boxH, ...data };
      nodes.push(n);
      return n;
    };
    const wire = (points, paint, branch = "", arrow = true) => links.push({ points, paint, branch, arrow });
    const down = (from, to, bend, paint = signal(to), branch = "") => {
      const a = port(from, "bottom"), b = port(to, "top");
      const middle = bend ?? (a[1] + b[1]) / 2;
      wire(a[0] === b[0] ? [a, b] : [a, [a[0], middle], [b[0], middle], b], paint, branch);
    };
    if (petProject(t)) return petGraphModel(t, { width, nodes, links, joins, tags, add, down, wire, port, signal });
    const jobBox = (j, x, top, w) => {
      const material = t.prep[j.material], step = t.steps?.[j.index];
      const isOwner = !step && !material;
      const state = isOwner ? workState : j.state;
      const input = j.wait ? j.wait.result :
        isOwner && t.prep.length ? t.prep.map((p) => p.title).join("、") : trigger;
      const output = material ? material.title : step ? step.result : version;
      return add({
        x, y: top, w, state, by: j.by, job: j, name: isOwner ? heading(t) : j.name,
        number: step ? j.index + 1 : null, input, output,
        inputLabel: j.wait ? handoff.get(j.wait.name) : t.id === "sync-sdd" ? "群消息同步需求"
          : t.id === "chat-study" ? "群聊体验调研需求" : null,
        outputLabel: step && handoff.get(step.name),
        cause: j.wait && j.state === "queued" ? "等待「" + j.wait.name + "」完成" : "",
        more: material?.text, control: isOwner && state === "running" ? "finish:" + t.id : "",
      });
    };

    let tail;
    if (t.layout === "plan") {
      // The ordered plan alternates direction each row, so a four-step SDD fits in two rows.
      const steps = jobs.map((j, i) => jobBox(j, [191, 543, 543, 191][i % 4], y + Math.floor(i / 2) * rowH, 284));
      for (const n of steps) {
        const prev = steps[t.steps[n.job.index].after];
        if (!prev) continue;
        if (prev.y !== n.y) down(prev, n);
        else {
          const forward = n.x > prev.x;
          wire([port(prev, forward ? "right" : "left"), port(n, forward ? "left" : "right")], signal(n));
        }
      }
      tail = steps.at(-1);
      y = tail.y + tail.h + 48;
    } else {
      // Entries with no dependency fan out independently. Only terminal outputs join.
      const prep = group ? jobs : jobs.slice(0, -1);
      const roots = prep.filter((j) => !j.wait);
      const count = roots.length;
      width = Math.max(W, count * 232 + 34);
      if (count) {
        const head = add({ x: width/2, y, name: group ? "分配调研方向" : "分配输入材料",
          by: user, state: t.state==="planning"?"planning":"done", input: trigger, output: count + " 项独立分工", h: 86, w: 344, compact: true });
        y += head.h + 52;
        const gap = Math.min(298, (width - 34) / count);
        const mapped = new Map();
        let low = y;
        for (const j of prep) {
          const before = group && mapped.get(j.wait);
          const x = before ? before.x : width/2 + (roots.indexOf(j) - (count-1)/2) * gap;
          const n = jobBox(j, x, before ? before.y + rowH : y, gap - 14);
          if (group) mapped.set(t.steps[j.index], n);
          down(before || head, n);
          low = Math.max(low, n.y + n.h);
        }
        const terminals = nodes.slice(1).filter((n) => !group || !prep.some((j) => j.wait === t.steps[n.job.index]));
        y = low + 54;
        tail = group ? add({ x: width/2, y, by: author, name: "汇总调研结果", compact: true, h: 86, w: 344,
          input: prep.map((j) => nameOf(j.by) + " · " + j.name + "：" +
            (j.state === "done" ? t.steps[j.index].result : workLabel(j.state))).join("\n"),
          inputLabel: roots.length + " 路调研结果", output: version,
          state: !allDone ? cancelled ? "cancelled" : "ready" : last(t) ? "done" : workState })
          : jobBox(jobs.at(-1), width/2, y, 322);
        // Paint completed legs up to the merge; the shared leg activates only after the join.
        const mid = y - 26;
        for (const n of terminals) {
          const start = port(n, "bottom");
          wire(n.x === tail.x ? [start, [n.x, mid]] : [start, [n.x, mid], [tail.x, mid]], n.state === "done" ? "taken" : "future", "", false);
        }
        if (terminals.length > 1) joins.push({ x: tail.x, y: mid, paint: signal(tail) });
        wire([[tail.x, mid], port(tail, "top")], signal(tail));
      } else tail = jobBox(jobs.at(-1), width/2, y, 322);
      y += tail.h + 42;
    }

    if (t.state === "asking" || t.versions.some((v) => v.response)) {
      const answer = t.versions.find((v) => v.response)?.response;
      const ask = add({ x: width/2, y, by: "me", name: "确认初稿偏好", state: answer ? "done" : t.state,
        input: t.kind === "cover" ? "主标题、画面信息" : "读者、清单栏目",
        output: answer ? [answer.single, ...answer.multi].join("、") : "偏好反馈", w: 322 });
      down(tail, ask);
      y += ask.h + 42;
      tail = ask;
    }

    const checked = t.state === "done", reviewing = t.state === "review";
    const rejected = [...t.versions].reverse().find((v) => v.rejected);
    const fixing = !!rejected && !checked && !cancelled && !reviewing;
    const choiceState = checked ? "done" : cancelled ? "cancelled" : reviewing ? "review" : "future";
    const gate = add({ x: width/2, y, w: 304, h: 90, gate: group ? "SWITCH" : "IF", state: choiceState,
      name: group ? "审核决定" : t.mode === "auto" ? "格式校验通过？" : "验收通过？",
      by: t.mode === "auto" ? author : "me", input: version, output: checked ? "通过" : cancelled ? "已取消" :
        group ? "通过 / 修改 / 取消" : "通过 / 退回修改" });
    down(tail, gate, undefined, rejected ? "taken" : signal(gate));
    const gap = group ? 231 : 322;
    const branchTop = gate.y + gate.h + 68;
    const common = { y: branchTop, w: gap - 18, h: boxH };
    const choices = [
      { code: group ? "CASE · 通过" : "是 · 通过", name: "交付最终版", by: user, input: "审核通过的版本",
        output: checked ? version : "已确认的最终稿", state: checked ? "done" : null, cmd: "approve:" + t.id + ":" + t.versions.length },
      { code: group ? "CASE · 修改" : "否 · 退回", name: "修改后重新提交", by: author, input: rejected?.rejected || "审核意见",
        output: fixing ? "下一版" : rejected ? version : "修订稿", state: fixing ? t.state : rejected ? "done" : null, cmd: "revise:" + t.id },
    ];
    if (group || cancelled) choices.push({ code: group ? "CASE · 取消" : "中止", name: "取消任务", by: "me",
      input: "取消指令", output: "保留已有记录", state: cancelled ? "cancelled" : null, cmd: "stop:" + t.id });
    const jump = choices.length === 3 ? 231 : gap;
    const branches = choices.map((item, i) => {
      const n = add({ ...common, ...item, w: jump - 18, x: gate.x + (i - (choices.length - 1)/2) * jump,
        state: item.state || (!live(t) ? "bypassed" : "possible") });
      const branch = i + 1;
      const paint = item.state === "cancelled" ? "history" : i === 1 && rejected && !fixing ? "history" : signal(n);
      down(gate, n, gate.y + gate.h + 14, paint, branch);
      tags.push({ x: n.x, y: n.y - 27, text: item.code, branch, paint });
      return n;
    });
    const revise = branches[1];
    // A revised draft goes back to the same decision, without redoing upstream research.
    const bottom = branchTop + boxH + 24;
    wire([port(revise, "bottom"), [revise.x, bottom], [width - 10, bottom], [width - 10, y + gate.h/2], port(gate, "right")],
      rejected && !fixing ? "history" : "future", 2);
    const target = nodes.find((n) => ["planning", "running", "asking", "paused", "review"].includes(n.state))
      || branches.find((n) => n.state === "cancelled" || n.state === "done") || gate;
    return { nodes, links, tags, joins, width, height: bottom + 24, target, gate, branches };
  }

  function drawNode(n, t) {
    const output = n.state === "done" || (n.state === "cancelled" && !n.job) ? "输出" : "预期输出";
    const body = `<span class="fgHead">${n.gate ? `<span class="fgKind">${n.gate}</span>` : n.number ? `<span class="fgNo">${String(n.number).padStart(2,"0")}</span>` : ""}
      <b class="cut">${esc(n.name)}</b>${status(n.state)}</span>
      ${label("输入", n.inputLabel || n.input)}${label(output, n.outputLabel || n.output)}`;
    const cmd = n.job ? simulateButton(n.job) : "";
    const control = cmd || (n.cmd && n.state === "review" ? action("task:" + t.id, "审核", "arrow-up-right", "advance") :
      n.control ? action(n.control, "模拟完成", "chevrons-right", "advance") :
      n.state === "asking" ? action("task:" + t.id, "回答问题", "message-circle", "advance") :
      n.gate && n.state === "review" ? action("task:" + t.id, "审核", "arrow-up-right", "advance") : "");
    return `<section class="fgNode" data-state="${n.state}" data-key="${n.key}"
        style="left:${n.x - n.w/2}px;top:${n.y}px;width:${n.w}px;height:${n.h}px">
      <button class="fgRead" data-fg-node="${n.key}" title="查看节点 · ${esc(n.name)}">
        ${n.gate || n.compact
          ? `<span class="fgHead">${n.gate ? `<span class="fgKind">${n.gate}</span>` : icon("git-branch",15)}<b class="cut">${esc(n.name)}</b>${who(n.by)}${status(n.state)}</span>
             ${label("输入", n.inputLabel || n.input)}${label(output, n.output)}`
          : body}
      </button>
      ${n.gate || n.compact ? "" : `<div class="fgFoot">${who(n.by)}${control || (n.cause ? '<small>等待上游</small>' : "")}</div>`}
    </section>`;
  }

  const tool = (key, title, symbol, text = "") => `<button type="button" data-fg-view="${key}" title="${title}" aria-label="${title}">${icon(symbol, 15)}${text}</button>`;
  function renderMap(g, t) {
    if (!t) return empty("发起协作后可以在这里查看任务流转。", "git-branch");
    const model = build(t);
    const { nodes, links, tags, joins, width, height } = model;
    const markers = { ...colors, preview: "#7959c5" };
    return `<section class="fgWrap" aria-label="${esc(t.title)} 流程图">
      <div class="fgScroll" tabindex="0" aria-label="流程画布，可拖动或滚动">
        <div class="fgArea"><div class="fgMap" style="width:${width}px;height:${height}px">
          <svg width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" aria-hidden="true">
            <defs>${Object.entries(markers).map(([key,color]) => `<marker id="fg-${key}" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto"><path d="M0 0 L8 4 L0 8Z" fill="${color}"/></marker>`).join("")}</defs>
            ${links.map(({points, paint, branch, arrow}) => `<path d="${path(points)}" class="fgWire" data-route="${branch}" data-paint="${paint}" fill="none" stroke="${colors[paint]}" ${arrow ? 'marker-end="url(#fg-' + paint + ')"' : ""}/>`).join("")}
            ${joins.map(({x, y, paint}) => `<circle cx="${x}" cy="${y}" r="4.5" stroke="white" fill="${colors[paint]}"/>`).join("")}
          </svg>
          ${nodes.map((n) => drawNode(n, t)).join("")}
          ${tags.map((tag) => `<button class="fgEdge" data-route="${tag.branch}" data-paint="${tag.paint}" aria-pressed="false"
            title="预览分支 · ${tag.text}" style="left:${tag.x}px;top:${tag.y}px">${tag.text}</button>`).join("")}
        </div></div>
      </div>
      <div class="fgDock">
        <div class="fgLegend"><span>已流转</span><span>待流转</span></div>
        <div class="fgActions">
          ${tool("current", "定位当前节点", "circle-dot", "当前")}
          ${tool("decision", "定位条件分支", "git-branch", "分支")}
          ${tool("out", "缩小", "minus")}<button type="button" data-fg-view="reset" title="恢复默认缩放">100%</button>
          ${tool("in", "放大", "plus")}${tool("fit", "适应画布", "expand")}
        </div>
      </div>
      <button class="fgPreview" hidden type="button" title="退出分支预览"></button>
    </section>`;
  }

  function inspect(t, n, model) {
    const j = n.job;
    const more = n.more ? `<p class="reason">${esc(n.more)}</p>` : "";
    const others = n.by === "me" ? [] : assignmentsFor(current(), n.by).filter((a) =>
      ["running", "queued"].includes(a.state) &&
      !(j && a.t === t && a.index === j.index && a.material === j.material));
    let controls = j ? simulateButton(j) : "";
    if (n.control) controls = action(n.control, "模拟完成", "chevrons-right", "primary");
    if (n.cmd && t.state === "review") controls = action(n.cmd, petProject(t) ? "确认交付" : n.name, "", "primary");
    if (["planning","permission","blocked"].includes(n.state)) controls = action("task:"+t.id,n.state==="planning"?"查看计划":"查看权限","arrow-up-right","primary");
    if (t.state === "paused") controls = action("resume:" + t.id, "继续执行", "play", "primary");
    const label = n.state === "done" || (n.state === "cancelled" && !n.job) ? "输出" : "预期输出";
    dialog("节点详情", `<div class="fgInspection">
      <div class="fgHead"><h3>${esc(n.name)}</h3>${status(n.state)}</div>
      <div class="fgHead">${who(n.by)}<small class="cut">${esc(t.title)}</small></div>
      ${n.cause ? `<p class="fgWait">${icon("clock-3",15)} ${esc(n.cause)}</p>` : ""}
      <dl><dt>输入</dt><dd>${esc(n.input)}</dd><dt>${label}</dt><dd>${esc(n.output)}${more}</dd>
      ${others.length ? `<dt>${esc(nameOf(n.by))} 在本群的其他分工</dt>
        <dd class="fgOtherJobs">${others.map((a) => `<div>${status(a.state)}<span>${esc(a.name)}</span><small>${esc(a.t.title)}</small></div>`).join("")}</dd>` : ""}
      ${n.gate ? `<dt>条件分支</dt><dd>${(n.branches || model.branches).map((a) => esc(a.code + " → @" + nameOf(a.by) + " " + a.name)).join("<br>")}</dd>` : ""}</dl>
      <div class="control">${controls}${action("task:" + t.id, "任务详情", "arrow-up-right")}
        ${live(t) ? action("intervene:" + t.id + (n.by === "me" ? "" : ":" + n.by), "介入", "message-circle", "intervene") : ""}
      </div></div>`);
    modal.dataset.watch = t.id;
    $(".fgInspection .control").onclick = (event) => {
      if (event.target.closest("[data-act]")) modal.close();
    };
  }

  let observer, previous;
  function bind(g, t) {
    if (!t) return;
    const root = $(".fgWrap");
    if (!root) return;
    const model = build(t);
    const viewport = root.querySelector(".fgScroll"), area = root.querySelector(".fgArea"), map = root.querySelector(".fgMap");
    const readout = root.querySelector('[data-fg-view="reset"]'), preview = root.querySelector(".fgPreview");
    const prior = previous?.task === t ? previous : null;
    const view = previous = { task: t, target: model.target.key };
    const focus = model.gates?.find(n => n.source === petFocus);
    petFocus = null;
    let gateIndex = model.gates?.indexOf(focus || model.gate) ?? 0;
    let z = 1;
    const initial = () => Math.max(.88, Math.min(1, (viewport.clientWidth - 8) / model.width));
    function scale(value) {
      z = Math.max(.25, Math.min(value, 1.65));
      area.style.width = model.width * z + "px";
      area.style.height = model.height * z + "px";
      map.style.transform = "scale(" + z + ")";
      readout.textContent = Math.round(z * 100) + "%";
      view.zoom = z;
    }
    function locate(n) {
      viewport.scrollLeft = z * n.x - viewport.clientWidth / 2;
      viewport.scrollTop = z * (n.y + n.h / 2) - viewport.clientHeight / 2;
    }
    function decision(gate = model.gates?.[gateIndex] || model.gate) {
      viewport.scrollLeft = gate.x * z - viewport.clientWidth / 2;
      viewport.scrollTop = gate.y * z - 25;
      if (model.gates) gateIndex = (model.gates.indexOf(gate) + 1) % model.gates.length;
    }
    function remember() {
      view.x = viewport.scrollLeft;
      view.y = viewport.scrollTop;
    }
    function reset() {
      scale(initial());
      viewport.scrollTop = 0;
      viewport.scrollLeft = 0;
      if (model.target.condition && viewport.clientWidth > model.width * z - 30) {
        decision(model.target.condition);
        return;
      }
      if (model.target.y + model.target.h > viewport.clientHeight / z ||
        model.target.x + model.target.w / 2 > viewport.clientWidth / z) locate(model.target);
    }
    function choose(value) {
      const route = value && preview.dataset.route !== value ? value : "";
      preview.hidden = !route;
      preview.dataset.route = route;
      if (route) {
        const n = model.branches[Number(route)-1];
        preview.textContent = "分支预览 · " + n.name + "  ×";
        locate(n);
      }
      for (const el of root.querySelectorAll(".fgMap [data-route]")) {
        const on = !!route && el.dataset.route === route;
        el.classList.toggle("fgPreviewed", on);
        if (el.matches("button")) el.setAttribute("aria-pressed", String(on));
      }
      // Keep the selected path above shared edge segments, then restore the traversed path.
      for (const edge of root.querySelectorAll(route ? ".fgWire.fgPreviewed" : ".fgWire[data-route]:not([data-route='']):not([data-paint=future])"))
        edge.parentNode.append(edge);
    }
    root.addEventListener("click", (event) => {
      const node = event.target.closest("[data-fg-node]");
      if (node) return inspect(t, model.nodes[node.dataset.fgNode], model);
      const edge = event.target.closest(".fgEdge");
      if (edge) return choose(edge.dataset.route);
      if (event.target === preview) return choose("");
      const control = event.target.closest("[data-fg-view]")?.dataset.fgView;
      if (!control) return;
      if (control === "decision") { choose(""); return decision(); }
      if (control === "current") { choose(""); scale(initial()); locate(model.target); return; }
      if (control === "reset") return reset();
      if (control === "fit") {
        scale(Math.min(1, (viewport.clientHeight - 6) / model.height, (viewport.clientWidth - 12) / model.width));
        return;
      }
      const midX = (viewport.scrollLeft + viewport.clientWidth / 2 - area.offsetLeft) / z;
      const midY = (viewport.scrollTop + viewport.clientHeight / 2) / z;
      scale(z + (control === "in" ? .12 : -.12));
      viewport.scrollLeft = area.offsetLeft + midX * z - viewport.clientWidth / 2;
      viewport.scrollTop = midY * z - viewport.clientHeight / 2;
    });
    let drag;
    viewport.onpointerdown = (event) => {
      if (event.pointerType !== "mouse" || event.button !== 0 || event.target.closest("button")) return;
      drag = [event.clientX + viewport.scrollLeft, event.clientY + viewport.scrollTop];
      viewport.setPointerCapture(event.pointerId);
    };
    viewport.onpointermove = (event) => {
      if (!drag) return;
      viewport.scrollLeft = drag[0] - event.clientX;
      viewport.scrollTop = drag[1] - event.clientY;
    };
    viewport.onlostpointercapture = () => { drag = null; };
    viewport.onscroll = remember;
    if (focus) { scale(initial()); decision(focus); }
    else if (prior && prior.target === view.target) {
      scale(prior.zoom);
      viewport.scrollLeft = prior.x;
      viewport.scrollTop = prior.y;
    } else if (prior && model.gates) {
      scale(prior.zoom);
      if (model.target.condition && viewport.clientWidth > model.width * z - 30) decision(model.target.condition);
      else locate(model.target);
    } else reset();
    remember();
    observer?.disconnect();
    let width = viewport.clientWidth;
    observer = new ResizeObserver(() => {
      if (!root.isConnected) return observer.disconnect();
      if (width !== viewport.clientWidth) {
        width = viewport.clientWidth;
        reset();
      }
    });
    observer.observe(viewport);
  }
  return { renderMap, bind };
})();
function flowGraph(g, t) { return flowCanvas.renderMap(g, t); }
function bindFlowGraph(g, t) { flowCanvas.bind(g, t); }
