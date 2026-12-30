// Apply a chat decision once, keeping sufficient state to reverse only that edit.
function resumeTask(g, t) {
  if (t.pausedFrom) {
    t.state = t.pausedFrom;
    delete t.pausedFrom;
  } else queue(g, t);
}
function changeStamp(t) {
  return [pendingId(t), t.history.length, t.owner].join(":");
}
function savePoint(t) {
  return {
    state: t.state, pausedFrom: t.pausedFrom, owner: t.owner, run: t.run, due: t.due,
    preferences: t.preferences, tone: t.tone, heading: t.heading, mountainX: t.mountainX,
    versions: t.versions.length, feedback: t.feedback?.length || 0,
    reviewers: t.reviewers || [],
  };
}
function undoChange(g, m, convert) {
  const t = taskOf(m.topic, g);
  const step = m.change;
  if (!step || !t || m.reverted || changeStamp(t) !== step.stamp)
    return toast("任务已有后续操作，请查看最新版本");
  const { versions, feedback, ...before } = step.before;
  for (const key of ["preferences", "pausedFrom", "run", "due", "tone", "heading", "mountainX"]) delete t[key];
  Object.assign(t, before);
  t.versions.length = versions;
  if (t.feedback) t.feedback.length = feedback;
  schedule(g, t);
  noteEvent(t, "林一 撤销了「" + intentLabels[step.kind] + "」");
  delete m.result;
  delete m.v;
  delete m.change;
  delete g.messages[step.origin].targetTask;
  m.reverted = true;
  m.text = convert ? "已撤回这次操作，原任务保持不变。下面单独开一项任务。" : "已撤销这次操作，任务已恢复。";
  if (convert) return createFromChat(g, step);
  update();
  toast("已撤销，原任务已恢复");
}

function createFromChat(g, request) {
  const message = g.messages[request.origin];
  const ids = request.people.filter((id) => g.members.includes(id));
  const owner = ids.find((id) => id !== g.lead) ||
    (ids.includes(g.lead) && g.mode === "host" ? g.members.find((id) => id !== g.lead) : ids[0]) || g.lead;
  const title = request.body.replace(/^(?:请|另外|另开|另起|帮我|新建|新开|一个任务|任务[：:]|[\s，,：:])+/g, "") || request.body;
  const layout = ["host", "collab"].includes(g.mode) && suggestedLayout(request.body);
  const kind = layout || (g.mode !== "auto" && /旅行横幅|旅行海报|夏日横幅|夏日海报/.test(title) ? "cover" : "text");
  startTask({
    title: Array.from(title).slice(0, 30).join(""),
    goal: request.body || message.text, owner, kind,
    people: ids, origin: request.origin,
    mode: g.mode === "collab" ? "host" : g.mode,
    source: g.sources.find((f) => f.id === message.sourceId),
  });
}
function updateWork(t, request, file) {
  const feedback = request.body + (file ? " · " + file : "");
  (t.feedback ??= []).push(feedback);
  const changes = t.kind === "cover" ? coverEdits(t, request.body) : {};
  const v = last(t);
  if (t.kind === "cover") {
    for (const key of ["tone", "heading", "mountainX"]) if (key in changes) t[key] = changes[key];
    if (changes.details) t.preferences = { ...t.preferences, multi: changes.details };
  }
  if (!v || !needsUser(t)) return "要求已记下，下一版会带上这条意见。";
  if (t.kind === "cover" && !Object.keys(changes).length)
    return "已把意见记入任务，现有横幅保持不变。";
  const next = { ...v, ...changes, time: now(), by: t.owner, note: versionNote(t) };
  if (t.kind === "text") next.text = generateDraft(t);
  t.versions.push(next);
  const effects = [
    changes.tone && "配色换成了" + toneNames[changes.tone],
    changes.heading && "标题改为「" + changes.heading + "」",
    changes.mountainX != null && "调整了富士山的位置",
    changes.details && "移除了英文副标题",
  ].filter(Boolean);
  return (effects.join("，") || "已将要求写入清单") + "。请看第 " + t.versions.length + " 版。";
}
function discussionReply(t, body) {
  if (t?.kind === "cover" && /为什么|为何|考虑|理由/.test(body)) {
    if (/颜色|色|配色|蓝|橙|绿/.test(body)) {
      return /橙/.test(body) ? "落日橙能让画面更暖，适合傍晚的旅行氛围。"
        : /绿/.test(body) ? "松石绿呼应湖水和植被，能突出慢旅行的感觉。"
        : "海风蓝能把富士山和湖面连起来，也让前景的红色列车更醒目。";
    }
    return "我把主标题放在左侧，避免挡住山顶。下方的列车把视线引向远山。";
  }
  return "收到，我们先在群里讨论，任务保持原样。";
}
function evaluateWork(t, id) {
  const other = id === t.owner ? "" : "@" + assignee(t) + " ";
  const title = last(t)?.heading || t.heading;
  if (t.kind === "cover") {
    return other + (title ? "「" + title + "」" : "这版横幅") +
      (title?.length > 6 ? "的标题偏长，建议压缩到六个字以内，给山景留白。"
        : "的标题够短，红色列车也很突出。建议把副标题再缩小一点，让视线先落在主标题上。");
  }
  return other + "我建议把「" + t.title + "」的验收项逐一对应到负责人和截止时间，交付前再检查一遍。";
}
function applyIntent(g, request, t) {
  const { kind, people, origin } = request;
  if (kind === "create") return createFromChat(g, request);
  const speaker = people[0] || t?.owner || g.lead;
  const reply = (text, extra = {}) => post(g, speaker, "@林一 " + text, { topic: t?.id, ...extra });
  if (kind === "closed" || !t || !live(t)) {
    reply("这项任务已经结束。需要继续时，可以把这条消息转为新任务。", { offer: origin });
    return update(true);
  }
  g.messages[origin].targetTask = t.id;
  if (t.state==="planning") {
    if (kind==="edit") return amendPlan(g,t,request.body);
    reply("请先确认计划，批准后才会开始执行。",{ref:t.id});
    update(true);
    return showTask(t);
  }
  if (["assign","edit"].includes(kind) && executionOf(agent(people.at(-1) || t.owner)).mode==="chat") {
    reply("我处于 Chat 模式，只参与讨论。",{ref:t.id});
    return update(true);
  }
  if (kind === "approve") {
    if (t.state === "review") {
      reply("请核对最终版，确认后再交付。", { ref: t.id });
      update(true);
      return taskAction("approve", t, t.versions.length);
    }
    reply("这项任务还没有可交付的待审核版本。", { ref: t.id });
    return update(true);
  }
  const before = savePoint(t);
  let description, label;
  if (kind === "edit") {
    description = updateWork(t, request, g.messages[origin].file);
    if (speaker !== t.owner) description = "@" + assignee(t) + " " + description;
    label = "已更新要求";
  } else if (kind === "pause") {
    if (t.state === "paused") {
      reply("任务已经暂停。", { ref: t.id });
      return update(true);
    }
    if (t.state !== "running") t.pausedFrom = t.state;
    t.state = "paused";
    schedule(g, t);
    description = "已暂停，现有成果和进度都保留。";
    label = "已暂停";
  } else if (kind === "resume") {
    if (t.state !== "paused") {
      reply("任务当前" + phases[t.state] + "，无需恢复。", { ref: t.id });
      return update(true);
    }
    resumeTask(g, t);
    description = "已恢复到暂停前的步骤，目前" + phases[t.state] + "。";
    label = "已恢复";
  } else if (kind === "assign") {
    const to = people.at(-1);
    if (!to || !g.members.includes(to) || to === t.owner) {
      reply("请用「改派给 @成员」指定新的执行者。", { ref: t.id });
      return update(true);
    }
    t.owner = to;
    description = "已改派给 @" + nameOf(to) + "，之前的版本会保留。";
    label = "已改派";
  } else if (kind === "review") {
    t.reviewers = [...new Set([...(t.reviewers || []), ...people])];
    description = evaluateWork(t, speaker);
    label = "已参与评审";
  } else return;
  noteEvent(t, "林一 · " + label + "　" + g.messages[origin].text);
  const extra = { change: { ...request, label, before, stamp: changeStamp(t) } };
  if (t.versions.length > before.versions) Object.assign(extra, { result: t.id, v: t.versions.length });
  reply(description, extra);
  if (kind === "review") {
    noteEvent(t, nameOf(speaker) + " 评审：" + description);
    extra.change.stamp = changeStamp(t);
  }
  flowId = t.id;
  update(true);
}

function routeMessage(g, text, people) {
  const { kind, t, tasks, operation, body } = inferIntent(g, text, people);
  const origin = g.messages.length;
  const source = attachments[g.id];
  const request = { origin, people, body, kind: operation || kind };
  const messageText = people.length && !text.match(mentionPattern)
    ? "@" + nameOf(people[0]) + " " + (text || "分享了参考材料") : text;
  post(g, "me", messageText || "分享了参考材料", {
    sent: true, quote: quoteOf(g), file: source?.title, sourceId: source?.id,
  });
  emptyDraft(g);
  if (kind === "clarify") {
    const question = tasks.length ? "你指的是哪个任务？" : "目前没有匹配的任务，要单独新建一项吗？";
    post(g, people[0] || g.lead, "@林一 " + question, {
      request: uid(), clarify: { ...request, ids: tasks.map((x) => x.id) },
    });
    update(true);
    return;
  }
  if (kind === "progress" || kind === "chat") {
    if (t) g.messages[origin].targetTask = t.id;
    const targets = people.length ? people : [t?.owner || g.lead];
    for (const id of targets) {
      let response;
      if (kind === "progress") {
        const list = t ? [t] : tasks.filter((x) => involves(x, id));
        response = list.map((x) => {
          const status = live(x) && involves(x, id) && !x.reviewers?.includes(id)
            ? progressReply(x, id) : phases[x.state] + "，由 @" + assignee(x) + " 负责。";
          return "「" + x.title + "」" + status;
        }).join("\n") || "目前没有我参与的进行中任务。";
      } else response = discussionReply(t, body);
      post(g, id, "@林一 " + response, { topic: t?.id, offer: origin });
    }
    update(true);
    $("#draft")?.focus();
    return;
  }
  applyIntent(g, request, t);
}
