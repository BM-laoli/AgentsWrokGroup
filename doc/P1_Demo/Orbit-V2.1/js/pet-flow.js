// Project-specific layout, using the same nodes, edge paths and inspector as the other graphs.
let petFocus;
function petGraphModel(t, drawing) {
  const { width, nodes, links, joins, tags, add, down, wire, port, signal } = drawing;
  const jobs = petJobs(t), gates = [], branches = [], mid = width / 2;
  const stopped = t.state === "cancelled";
  const byKey = new Map(jobs.map(j => [t.steps[j.index].key, j]));
  const outputs = { art: "三套表情和状态映射表", desktop: "可拖动、可暂停的桌宠窗口" };
  function stepNode(key, x, y, w, extra = {}) {
    const job = byKey.get(key);
    const step = t.steps[job.index];
    const input = job.inputs.map(s => s.done ? s.result : s.name).join("\n") || t.goal;
    return add({ x, y, w, by: job.by, name: job.name, state: job.state, job, input,
      inputLabel: key === "desktop" ? "计时事件 + 三套表情" : job.inputs.length ? job.inputs[0].name : "PyServer + PyQt5 桌宠需求",
      output: step.result || step.expected, outputLabel: step.sample?.title || outputs[key], cause: ["permission","blocked"].includes(job.state) ? requestFor(t).title+" · "+workLabel(job.state) : job.wait ? assignmentInfo(job) : "",
      ...extra });
  }
  function decisionRow(source, y, positions, nodeWidth) {
    const step = t.steps[source.job.index];
    const spec = petGate(step), choice = spec.selected;
    const gate = add({ x: source.x, y, w: 364, h: 90, by: spec.by, name: spec.name,
      gate: spec.gate, source: step.key, branches: [],
      input: source.output, inputLabel: step.sample?.title, output: choice ? "@" + nameOf(choice.by) + " · " + choice.name
        : spec.gate === "IF" ? "修正计时 / 接入信号" : "计时修复 / 表情修复 / 打包",
      state: choice ? "done" : stopped ? "cancelled" : "future" });
    gates.push(gate);
    down(source, gate);
    for (const [i, c] of spec.choices.entries()) {
      const x = positions[i], top = y + gate.h + 60;
      const picked = c === choice;
      const n = picked ? stepNode(spec.key, x, top, nodeWidth, { inputLabel: step.sample.title })
        : add({ x, y: top, w: nodeWidth, name: c.name, by: c.by, input: c.label, output: c.result,
          state: choice || stopped ? "bypassed" : "possible" });
      n.outputLabel = c.output;
      n.code = c.label;
      n.outcome = c.id;
      n.condition = gate;
      gate.branches.push(n);
      const route = branches.push(n), paint = picked ? signal(n) : "future";
      down(gate, n, y + gate.h + 14, paint, route);
      tags.push({ x, y: top - 26, text: c.label, branch: route, paint });
      if (picked) gate.chosen = n;
    }
    return gate;
  }

  const start = stepNode("scope", mid, 16, 368, { compact: true, h: 86 });
  const clock = stepNode("clock", 243, 138, 338);
  const art = stepNode("art", 604, 138, 226);
  down(start, clock);
  down(start, art);
  const check = decisionRow(clock, 292, [125, 361], 220);
  const desktop = stepNode("desktop", mid, 624, 312);
  // Both timer candidates can supply the left input. Artwork is independently required.
  const mergeY = desktop.y - 30;
  for (const n of [...check.branches, art]) {
    const start = port(n, "bottom");
    const finish = [mid, mergeY];
    const paint = n.state === "done" ? "taken" : "future";
    const route = n === art ? "" : branches.indexOf(n) + 1;
    wire([start, [n.x, mergeY], finish], paint, route, false);
  }
  joins.push({ x: mid, y: mergeY, paint: signal(desktop) });
  wire([[mid, mergeY], port(desktop, "top")], signal(desktop));

  let tail = desktop, y = desktop.y + desktop.h + 40;
  for (const s of t.steps.filter(s => s.round)) {
    const test = stepNode(s.key, mid, y, 318);
    down(tail, test, undefined, signal(test), tail.condition ? branches.indexOf(tail) + 1 : "");
    const gate = decisionRow(test, y + test.h + 34, [133, mid, width - 133], 218);
    tail = gate.chosen || gate.branches[1];
    y = tail.y + tail.h + 54;
  }
  if (gates.at(-1).chosen?.outcome === "pass") {
    const done = t.state === "done";
    const close = add({ x: mid, y, w: 332, name: "确认预览版记录", by: "me",
      input: last(t) ? fileName(t) : "打包清单与联调报告", output: done ? "已确认最终稿" : "验收意见",
      state: done ? "done" : stopped ? "cancelled" : t.state === "review" ? "review" : "future",
      cmd: "approve:" + t.id + ":" + t.versions.length });
    down(tail, close, undefined, signal(close), branches.indexOf(tail) + 1);
    tail = close;
  }
  const target = nodes.find(n=>["planning","permission","blocked"].includes(n.state))
    || branches.find(n => n.state === "running")
    || nodes.find(n => ["running", "review", "paused"].includes(n.state)) || tail;
  return { nodes, links, tags, joins, width, height: tail.y + tail.h + 24, target, gates, branches,
    gate: gates.find(g => !g.chosen) || gates.at(-1) };
}
