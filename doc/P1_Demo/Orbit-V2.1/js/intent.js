// Offline intent rules. Only an explicit action or a task-specific instruction
// can change work. Quotes bind to IDs, not to whichever task is currently first.
const intentLabels = {
  create: "新建任务", edit: "补充要求", progress: "查询进度", chat: "群聊",
  pause: "暂停任务", resume: "恢复任务", review: "邀请评审", assign: "改派任务",
  approve: "确认交付", clarify: "需要确认任务",
};
const relatedTask = (m) => m && (m.topic || m.plan || m.result || m.ref || m.delivery || m.targetTask || m.created);
const involves = (t, id) => t.owner === id || (t.mode !== "manual" && t.lead === id)
  || t.steps?.some((s) => s.by === id) || t.prep.some((p) => p.by === id) || t.reviewers?.includes(id);
function withoutTags(text, g) {
  const members = roster(g, topicOf(g));
  return text.replace(mentionPattern, (tag) => {
    const a = resolveTag(tag, members);
    return a ? tag.slice(a.name.length + 1) : tag;
  }).trim();
}
function classify(text) {
  const s = text.trim();
  if (/^(?:随便聊聊|只聊|只问|仅讨论)|先?不要?(?:动|改|暂停|停|创建|新建|交付|执行)|不用(?:改|停|新建)|别(?:改|动|停|交付)|不必|假如|如果/.test(s)) return "chat";
  if (/^(?:为什么|为何|怎么想|解释|能否解释|请问为什么)|什么原因|为什么选|出于什么考虑/.test(s)) return "chat";
  if (/^(?:请|帮我|麻烦)?(?:另开|另起|单独开|另外(?:帮我)?(?:设计|做|写|画|开|创建)|新建|新开|开个新|开启新|创建新)/.test(s)) return "create";
  if (/进[度展]|做到哪|做完了?吗|完成了?吗|做好了?吗|怎么样了|目前状态|什么状态|还要多久|到哪一步|什么情况|完成多少|还差多少|好了没|做得怎么样/.test(s)) return "progress";
  if (/评审|点评|评估一下|帮忙看看|怎么看|觉得.{0,40}(怎么样|如何|合适|好看|可以吗)|有什么建议/.test(s)) return "review";
  if (/(?:能不能|要不要|是否|可以|需要|应该).{0,8}(?:暂停|停一下|恢复|交付|通过|新建).*吗?[?？]$/.test(s)) return "chat";
  if (/另(?:起|开|做|建)|新(?:开|建|增|起|创建)(?:一个|一[项份张]|个|的)?(?:任务|工作|项目|需求|task)|新任务|独立任务|再(?:帮我)?(?:做|写|设计|画|建)(?:一个|一份|一张|个|套)/i.test(s)) return "create";
  if (/暂停|停一?下|先停|停一停|先放一放|先等等|先别做|停掉/.test(s)) return "pause";
  if (/恢复(?:执行|任务|工作)?|继续(?:执行|做|跑|吧|工作|推进)|^继续[。！! ]*$/.test(s)) return "resume";
  if (/改派|转交|换人|改由|交给$|交给.{0,12}(?:来做|负责|接手)|换成.{0,12}(?:负责|执行)/.test(s)) return "assign";
  if (/^(?:这版|这个|这个任务|就这样[，,]?|确认|我同意|可以)?\s*(?:通过并交付|审核通过|审批通过|确认交付|交付吧|直接交付|通过)[。！! ]*$/.test(s)) return "approve";
  if (/改成|改为|换成|换为|调成|调为|设为|改一下|改下|改改|调一下|换一下|更改|更换|再调|修改|补充|加上|再加|加一|添加|删掉|删除|去掉|取消掉|保留|移除|不要|调整|优化|放大|缩小|挪|移到|移动|重做|重写|退回|返工|修正|替换|重新|靠[左右]|往[左右上下]|向[左右上下]|[左右上下]移|小一点|大一点|亮一点|暗一点|变成|换个|再做一版|改一版|标题用|标题[：:改换]|背景用|配色用|改[个下]|换[个下]|改.*(色|版|字)|加.{0,6}(列|项|栏)/.test(s)) return "edit";
  if (suggestedLayout(s) && /规划|起草|编写|写|调研|调查|研究|做一/.test(s) && !/[?？]$/.test(s)) return "create";
  if (/^(请|麻烦|辛苦|帮我|帮忙|给我|你来|你负责|做个|设计个|写个|做一|写一|生成|设计一|整理一|画一|创建|新建|开个|开一|做份|写份|起草|设计|写个|出一|开发|制作|拟一|整理|调研)/.test(s) && /做|写|画|建|生成|设计|整理|实现|开发|起草|制作|完成|调研|创建|开个|开一/.test(s) && !/[?？]$/.test(s)) return "create";
  return "chat";
}
function taskMatches(tasks, text) {
  const canon = (s) => s.toLowerCase().replace(/[\s「」《》·，。！？、]/g, "");
  const query = canon(text);
  const exact = tasks.filter((t) => query.includes(canon(t.title)));
  if (exact.length) return exact;
  return tasks.filter((t) => {
    const title = canon(t.title);
    return (query.length >= 2 && title.includes(query)) ||
      t.title.split(/[ ·，。]+/).some((w) => w.length >= 2 && query.includes(canon(w))) ||
      ["主视觉", "首页", "官网", "海报", "清单", "横幅", "logo", "落地页", "文案", "报告"]
        .some((w) => title.includes(w) && query.includes(w));
  });
}
function inferIntent(g, text, people) {
  const ctx = contextOf(g);
  const quoted = g.messages[ctx.reply];
  const body = withoutTags(text, g);
  let kind = classify(body);
  const lead = people[0] || quoted?.who;
  const liveTasks = g.tasks.filter(live);
  const named = taskMatches(liveTasks, body);
  const quoteId = relatedTask(quoted);
  const anchor = ctx.taskId || quoteId || (named.length === 1 ? named[0].id : undefined);
  const base = { kind, body, people };
  if (kind === "create") return base;
  if (ctx.taskId && kind === "chat" && !/[?？]|为什么|为何|不要改|不用改|别改/.test(body)) kind = "edit";
  const recent = g.messages.slice(-5).reverse().find((m) => relatedTask(m) && !m.reverted);
  const focus = taskOf(relatedTask(recent), g);
  let tasks = liveTasks.filter((t) => involves(t, lead));
  if (kind === "review" && !tasks.length) tasks = liveTasks;
  if (kind === "resume") tasks = tasks.filter((t) => t.state === "paused");
  if (anchor) {
    const t = taskOf(anchor, g);
    if (t && !live(t) && !["chat", "progress", "review"].includes(kind)) return { ...base, kind: "closed", t };
    tasks = t ? [t] : [];
  } else if (named.length) tasks = named;
  else if (focus && live(focus) && /这[个版张份次项]|刚才|上面|刚刚|刚发|当前|接着/.test(body)
    && (kind === "review" || tasks.includes(focus))) tasks = [focus];
  else if (kind === "review") {
    const others = g.members.filter((id) => id !== lead && body.toLowerCase().includes(nameOf(id).toLowerCase()));
    const owned = liveTasks.filter((t) => others.includes(t.owner));
    if (owned.length) tasks = owned;
  }
  const t = tasks.length === 1 ? tasks[0] : null;
  if (kind === "chat" || kind === "progress") return { ...base, kind, t, tasks };
  if (!t) return { ...base, kind: "clarify", operation: kind, tasks: tasks.length ? tasks : liveTasks };
  return { ...base, kind, t };
}

// Map the cover demo's editable parameters to the same SVG used by preview and download.
function coverEdits(t, text) {
  const v = last(t);
  const changed = {};
  const title = text.match(/(?:主标题|(?<!副)标题|题目|文案)(?:给我|请|改一下|就)?\s*(?:换成|改成|改为|换为|设为|定为|用|改|换|[：:])\s*[“「《"'‘]?([^，。！？,!?；;”」》"'’\n]{1,30})/);
  if (title && title[1].trim() && title[1].trim().length <= 12) changed.heading = title[1].trim();
  const style = title ? text.replace(title[0], "") : text;
  const color = style.match(/(?:改成|设为|改为|换成|换为|调成|调为|变成|用)\s*(?:落日|海风|松石)?(橙|蓝|绿|暖色|夕阳|冷色)/)?.[1] || style;
  if (/橙|暖色|落日|夕阳/.test(color)) changed.tone = "warm";
  else if (/绿|松石/.test(color)) changed.tone = "green";
  else if (/蓝|冷色/.test(color)) changed.tone = "blue";
  if (/山/.test(style) && /右|左|居中/.test(style)) {
    const offset = t.mountainX ?? v?.mountainX ?? 0;
    changed.mountainX = /居中/.test(style) ? -235 : Math.min(220, Math.max(-250, offset + (/右/.test(style) ? 100 : -100)));
  }
  if (/(英文|副标题)/.test(style) && /去掉|不要|移除|删除|删掉|只留中文/.test(style)) {
    changed.details = (v?.details || ["系列编号","英文副标题"]).filter((s) => s !== "英文副标题");
  }
  return changed;
}
