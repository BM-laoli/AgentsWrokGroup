// Questions are tied to the current version. Only a separate approval can release it.
const needsUser = t => ["planning","permission","asking","review"].includes(taskPhase(t));
const promptText = (kind) =>
  kind === "cover"
    ? "@林一 横幅初稿好了。请帮我定一下标题和画面上要显示的信息。"
    : "@林一 清单初稿好了。请确认给谁看，以及需要哪些栏目。";

function promptsFor(t) {
  if (t.kind === "cover")
    return [
      {
        title: "主标题用哪一句？",
        options: [
          ...new Set([
            last(t).heading,
            "盛夏来信",
            "循着风去旅行",
            "下一站，富士山",
          ]),
        ],
        placeholder: "自己填写标题（最多 12 字）",
        limit: 12,
      },
      {
        title: "横幅上还要显示哪些信息？",
        multiple: true,
        options: ["系列编号", "英文副标题", "富士山 · 日本", "夏季限定"],
        placeholder: "自填短句，例如「周末出发」",
        limit: 20,
      },
    ];
  return [
    {
      title: "这份清单主要给谁看？",
      options: ["执行团队", "项目负责人", "客户", "合作伙伴"],
      placeholder: "自己填写读者",
      limit: 60,
    },
    {
      title: "需要加入哪些栏目？",
      multiple: true,
      options: ["优先级", "负责人", "截止时间", "验收标准"],
      placeholder: "自填栏目，例如「预计成本」",
      limit: 60,
    },
  ];
}

const draftCache = new Map();
function showQuestions(t) {
  const stamp = pendingId(t);
  const key = "orbit:answer:" + t.id + ":" + t.versions.length;
  const v = last(t);
  const questions = promptsFor(t);
  const who = esc(assignee(t));
  let drafts = draftCache.get(key);
  try {
    drafts ??= JSON.parse(sessionStorage.getItem(key));
  } catch {}
  dialog(
    "任务详情",
    `
    <div class="between requestTitle"><h3 class="cut">${esc(t.title)}</h3>${badge(t.state)}</div>
    <agent-questions>
      <div class="asker">
        ${bot(agent(t.owner).color, 36)}
        <div class="grow"><b>${who}</b><span class="mention">@林一</span>
          <small class="cut">请确认这两项，我会按你的回答更新${t.kind === "cover" ? "横幅" : "清单"}。</small></div>
        <button type="button" data-act="version:${t.id}:${t.versions.length}" aria-label="预览当前版本">
          ${v.tone ? `<img src="${coverURL(v)}" alt="横幅缩略图">` : icon("file-text")} v${t.versions.length}
        </button>
      </div>
    </agent-questions>
    <details class="fold askInfo"><summary>分工与版本记录</summary>
      <p class="reason">${esc(t.goal)}</p><div class="meta">调度者　${esc(ownerName(t))}　 ·　 执行者　${who}</div>
      ${progress(t)}${historyView(t)}
      <div class="control">
        ${interveneButton(t)}
        ${t.mode === "manual" ? action("return:" + t.id, "交还托管", "sparkles") : action("take:" + t.id, "接管任务", "hand")}
        ${action("stop:" + t.id, "取消任务", "", "danger")}
      </div>
    </details>`,
  );
  modal.classList.add("questions");
  const form = modal.querySelector("agent-questions");
  form.configure(questions, drafts || []);
  form.addEventListener("answer-draft", ({ detail }) => {
    draftCache.set(key, detail);
    try {
      sessionStorage.setItem(key, JSON.stringify(detail));
    } catch {}
  });
  form.addEventListener("answer-later", closeDialog);
  form.addEventListener(
    "answer-submit",
    ({ detail }) => {
      if (!guard(t, stamp)) return;
      draftCache.delete(key);
      try {
        sessionStorage.removeItem(key);
      } catch {}
      submitAnswers(t, detail);
    },
    { once: true },
  );
}

function submitAnswers(t, [[single], multi]) {
  const g = current(),
    before = last(t),
    version = t.versions.length;
  const coverTask = t.kind === "cover";
  const summary =
    (coverTask ? "主标题" : "读者") +
    "：" +
    single +
    "\n" +
    (coverTask ? "画面信息" : "清单栏目") +
    "：" +
    multi.join("、");
  // Keep the exact answers with the original request, including free-text values.
  before.response = { single, multi, time: now() };
  t.preferences = { single, multi };
  if (coverTask) t.heading = single;
  const revised = { ...before, time: now(), note: versionNote(t, summary) };
  delete revised.response;
  if (coverTask) Object.assign(revised, { heading: single, details: multi });
  else revised.text = generateDraft(t);
  t.versions.push(revised);
  t.state = "review";
  noteEvent(t, "林一 回答 v" + version + " 的提问。" + summary);
  post(g, "me", "@" + assignee(t) + " " + summary, { ref: t.id, sent: true });
  post(g, t.owner, "@林一 已按你的回答更新，请确认最终版。", {
    result: t.id,
    v: version + 1,
  });
  modal.close();
  update(true);
  if (current().tasks.includes(t)) showVersion(t, version + 1);
}
