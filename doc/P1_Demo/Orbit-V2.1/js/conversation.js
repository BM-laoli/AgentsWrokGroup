// The same group roster drives the picker, clickable names and delivery.
// Temporary teammates can only be addressed in their own task.
const human = { id: "me", name: "林一", role: "群主" };
const openQuestions = (g) => g.messages.filter((m) => m.request && !m.answered && !m.retired);
const contextOf = (g) => conversations[g.id] || {};
const topicOf = (g) => taskOf(contextOf(g).taskId, g);
const speakerOf = (g) => contextOf(g).as || "me";
const quoteOf = (g) => {
  const m = g.messages[contextOf(g).reply];
  return m ? nameOf(m.who) + "：" + m.text.slice(0, 140) : "";
};
function roster(g, t) {
  return [
    agent(g.lead),
    ...g.members.filter((id) => id !== g.lead).map(agent),
    ...(t?.temporary || []),
    human,
  ];
}
const mentionPattern = /(?<![a-zA-Z0-9_.+-])[@＠][\p{L}\p{N}_-]+/gu;
function resolveTag(tag, members) {
  const raw = tag.slice(1).toLowerCase();
  return members
    .filter((a) => {
      const key = a.name.toLowerCase();
      return raw === key ||
        (raw.startsWith(key) && /^[\u3400-\u9fff]/u.test(raw.slice(key.length)));
    })
    .sort((a, b) => b.name.length - a.name.length)[0];
}
function mentionedAgents(text, g) {
  const members = g.members.map(agent);
  const ids = Array.from(text.matchAll(mentionPattern), ([tag]) => resolveTag(tag, members)?.id);
  return [...new Set(ids.filter(Boolean))];
}
function recipients(text, g) {
  const members = roster(g, topicOf(g));
  const ids = Array.from(text.matchAll(mentionPattern), ([tag]) => resolveTag(tag, members)?.id);
  if (ids.includes(undefined)) {
    toast("找不到这位成员，请从 @ 列表选择");
    return null;
  }
  if (ids.includes(speakerOf(g))) {
    toast("请选择其他群成员");
    return null;
  }
  return [...new Set(ids)];
}
function tags(text, g, t) {
  const members = roster(g, t);
  return esc(text).replace(mentionPattern, (tag) => {
    const a = resolveTag(tag, members);
    if (!a) return tag;
    const name = tag.slice(0, a.name.length + 1);
    const rest = tag.slice(name.length);
    if (a.id === "me") return '<span class="toMe">' + name + '</span>' + rest;
    if (a.temporary && !live(t)) return '<span class="mention">' + name + '</span>' + rest;
    const scope = a.temporary ? ":" + t.id : "";
    return `<button class="mention" data-act="talk:${a.id}${scope}" title="提及 ${esc(a.name)}">${name}</button>${rest}`;
  });
}
function chatName(g, id, t) {
  const a = agent(id);
  if (!g.members.includes(id) && !(a.temporary && t && live(t)))
    return `<b class="cut">${esc(a.name)}</b>`;
  const scope = t && live(t) ? ":" + t.id : "";
  return `<button type="button" class="chatName cut" data-act="talk:${id}${scope}" title="@${esc(a.name)}">${esc(a.name)}</button>`;
}
function interveneButton(t) {
  return live(t) ? action("intervene:" + t.id, "介入", "message-circle", "intervene") : "";
}

function interventionOptions(tasks) {
  return '<small class="menuTitle">选择要介入的任务</small>' +
    tasks.map((t) =>
      `<button class="option" data-act="intervene:${t.id}">${bot(agent(t.owner).color, 30)}
        <span class="grow"><b class="cut">${esc(t.title)}</b><small class="cut">${esc(assignee(t))} · ${phases[t.state]}</small></span></button>`
    ).join("");
}

function conversationBar(g) {
  const ctx = contextOf(g);
  const t = topicOf(g);
  const quote = quoteOf(g);
  if (!ctx.as && !t && !quote) return "";
  const title = ctx.as
    ? "模拟 " + nameOf(ctx.as) + " 发言 · 仅本条"
    : t ? "介入 · " + t.title : "引用回复";
  return `<div class="contextBar">${ctx.as ? bot(agent(ctx.as).color, 21) : icon(t ? "list-checks" : "undo-2", 16)}
    <div class="grow"><b class="cut">${esc(title)}</b>${quote ? '<small class="cut">' + esc(quote) + '</small>' : ""}</div>
    ${btn("unquote", "x", "取消" + (ctx.as ? "模拟" : t ? "介入" : "引用"), "icon", 15)}</div>`;
}
function resetContext(g) {
  const ctx = contextOf(g);
  if (ctx.as) {
    drafts[g.id] = ctx.previousDraft;
    if (ctx.previousAttachment) attachments[g.id] = ctx.previousAttachment;
    else delete attachments[g.id];
  }
  delete conversations[g.id];
}
function openChat(g, ctx, to) {
  if (modal.open) modal.close();
  if (ctx) {
    resetContext(g);
    if (ctx.as) {
      ctx.previousDraft = drafts[g.id] || "";
      ctx.previousAttachment = attachments[g.id];
      drafts[g.id] = "";
      delete attachments[g.id];
    }
    conversations[g.id] = ctx;
  }
  if (current() !== g || library || chosenInbox || tab !== "chat") chooseGroup(g);
  if (innerWidth <= 1080) details = false;
  if (innerWidth <= 760) side = false;
  render(false);
  const field = $("#draft");
  field.focus();
  field.setSelectionRange(field.value.length, field.value.length);
  if (to && to !== speakerOf(g) && roster(g, topicOf(g)).some((a) => a.id === to)) {
    if (field.value && !/\s$/.test(field.value)) field.setRangeText(" ", field.value.length, field.value.length, "end");
    mention(to);
  }
  if (ctx?.as) showPicker("pick");
}
function replyInChat(g, index) {
  const m = g.messages[index];
  if (!m) return;
  if (m.clarify && !m.answered && !m.retired) return openRoutingQuestion(g, m);
  const t = taskOf(relatedTask(m), g);
  openChat(g, { reply: index, taskId: t?.temporary?.some((a) => a.id === m.who) && live(t) ? t.id : undefined }, m.who);
}

function versionNote(t, note) {
  return [...new Set([note, ...(t.feedback || [])].filter(Boolean))].join("\n");
}

function progressReply(t, id) {
  if (t.steps && ["running", "paused"].includes(t.state)) {
    const jobs = workOf(t).filter((j) => j.by === id || id === t.lead);
    const summary = jobs.map((j) => (id === t.lead ? "@" + nameOf(j.by) + " " : "") +
      j.name + "（" + workLabel(j.state) + "）");
    return (summary.join("、") || phases[t.state]) + "。";
  }
  if (t.steps) return phases[t.state] + "。";
  const who = "@" + assignee(t);
  if (id === t.owner) {
    const version = "v" + t.versions.length;
    return {
      asking: version + " 的" + (t.kind === "cover" ? "标题和画面信息" : "读者和栏目") + "还需要你确认，收到后我再更新。",
      review: "我已提交 " + version + "，等你审核。需要调整可以直接退回。",
      running: "我正在做「" + t.title + "」的第 " + (t.versions.length + 1) + " 版。",
      paused: "「" + t.title + "」已暂停，等你安排下一步。",
    }[t.state];
  }
  if (id === t.lead && t.mode !== "manual") {
    const prep = t.prep.map((p) => "@" + nameOf(p.by) + " 的" + p.name).join("、");
    return (prep ? prep + "已完成。" : "") + who + " 负责" + heading(t) + "，目前" + phases[t.state] + "。";
  }
  const p = t.prep.find((p) => p.by === id);
  return "「" + p.name + "」已交给 " + who + "。" + p.text.split("\n")[0];
}

// A single simulated round avoids recursively replying to every @ in a handoff.
function respondInChat(g, sender, people, original) {
  for (const id of people) {
    if (id === "me") continue;
    const response = original?.request && original.who === id
      ? "收到，这个问题就按你的回复处理。"
      : id === g.lead ? "收到，我来协调分工。" : "收到，我来核对" + agent(id).role + "这部分。";
    post(g, id, "@" + nameOf(sender) + " " + response);
  }
}
function sendConversation(g, text, people) {
  const ctx = contextOf(g);
  const task = topicOf(g);
  const who = speakerOf(g);
  const original = g.messages[ctx.reply];
  if (ctx.taskId && (!task || !live(task))) return toast("任务已结束，请取消介入后在群中发送");
  if (ctx.as && !g.members.includes(who)) return toast("这位成员已离开群聊，请取消模拟");
  const content = withoutTags(text, g);
  if (!content.trim() && !attachments[g.id]) return toast("请补充消息内容");
  if (!people.length && task) people = [task.owner];
  if (!people.length && original && g.members.includes(original.who)) people = [original.who];
  if (who === "me" && !original?.request && (task || people.length || original)) {
    return routeMessage(g, text, people);
  }
  if (original?.request && !original.answered && !original.retired) {
    if (!people.includes(original.who)) return toast("请保留对提问人的 @，或取消引用");
    original.answered = true;
  }
  const body = text || "分享了参考材料";
  const messageText = people.length && !text.match(mentionPattern)
    ? "@" + nameOf(people[0]) + " " + body : body;
  post(g, who, messageText, {
    sent: true, quote: quoteOf(g), file: attachments[g.id]?.title,
    topic: task?.id, request: people.includes("me") ? uid() : undefined,
  });
  respondInChat(g, who, people, original);
  emptyDraft(g);
  update(true);
  $("#draft").focus();
}
