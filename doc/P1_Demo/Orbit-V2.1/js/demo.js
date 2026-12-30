const models = ["Claude Sonnet 4", "GPT-4.1", "Gemini 2.5 Pro", "DeepSeek V3"];
const defaults = [
  [
    "Atlas",
    "项目统筹",
    "理解用户的目标，安排合适的成员分工，汇总成果并提醒用户确认。",
  ],
  ["Mika", "视觉设计", "根据项目气质探索视觉方向，说明配色、构图和画面细节。"],
  ["Echo", "文案策划", "用短句表达有画面感的创意，为每个方案搭配标题和说明。"],
  ["Scout", "调研分析", "梳理用户需求与同类产品，标明信息来源和待验证的假设。"],
  ["Nova", "前端开发", "拆解交互需求，提供实现建议并关注移动端体验。"],
  ["Pico", "质量审核", "逐条核查交付内容，给出可操作的修改建议。"],
];
const agents = defaults.map(([name, role, prompt], i) => ({
  id: "a" + i,
  name,
  role,
  prompt,
  color: i,
  model: models[i % 4],
}));
function group(id, name, path, ids) {
  const members = ids.map((i) => "a" + i);
  return {
    id,
    name,
    path,
    members,
    lead: members[0],
    mode: "manual",
    messages: [],
  };
}
const initial = {
  current: "orbit-team",
  agents,
  groups: [
    group("g0", "夏日漫游企划", "~/Projects/Summer-Trip", [0, 1, 2, 3]),
  ],
};
const modes = {
  manual: ["手动调度", "hand", "你点名派单，成果由你验收"],
  collab: ["自由协作", "messages-square", "成员交换建议，你决定是否立项"],
  host: ["主 Agent 托管", "sparkles", "直接发目标由主 Agent 分工，@ 成员可单独讨论"],
  auto: ["全自动", "workflow", "直接发目标自动交付清单，@ 成员可单独讨论"],
};
const phases = {
  planning: "待批准",
  permission: "待授权",
  blocked: "已阻止",
  running: "进行中",
  asking: "待你回答",
  review: "待审核",
  paused: "已暂停",
  done: "已交付",
  cancelled: "已取消",
};
const tabs = {
  chat: ["消息", "message-circle"],
  flow: ["协作", "git-branch"],
  memory: ["群记忆", "book-marked"],
};
const toneNames = { blue: "海风蓝", warm: "落日橙", green: "松石绿" };
const tabLabel = (mode) => modes[mode][0];
const freshGroup = () => ({ tasks: [], notes: [], sources: [] });
for (const g of initial.groups) Object.assign(g, freshGroup());
function seedGroup() {
  const g = initial.groups[0];
  g.mode = "host";
  g.notes = [
    {
      id: "note0",
      body: "品牌主张是慢旅行。画面要有生活气息，保留真实的出行细节。",
      by: "林一",
    },
  ];
  g.tasks = [
    {
      id: "rail",
      title: "夏日漫游 · 首期主视觉",
      goal: "做一张夏日旅行横幅，保留富士山和红色列车，定稿前让我确认。",
      kind: "cover",
      mode: "host",
      owner: "a1",
      lead: "a0",
      state: "asking",
      time: "10:24",
      memory: g.notes.map((n) => n.body),
      prep: [
        {
          by: "a3",
          name: "目的地调研",
          title: "目的地调研.md",
          text: "选址：日本山梨县，河口湖沿岸。\n\n场景元素：富士山雪顶、湖蓝色水面、岸边行驶的列车。\n\n构图建议：远山靠右，左上留出标题位置。画面用于概念展示，列车线路为艺术创作。",
        },
        {
          by: "a2",
          name: "标题文案",
          title: "海报文案.md",
          text: "主标题：夏日漫游\n副标题：A journey by rail\n系列编号：SUMMER / 01\n\n备选：盛夏来信、坐上夏天的列车。",
        },
      ],
      versions: [
        { tone: "blue", heading: "夏日漫游", by: "a1", time: "10:24" },
      ],
      history: [
        ["10:20", "林一 委托 Atlas 统筹，保留定稿确认权"],
        ["10:22", "Scout 与 Echo 已交付调研和文案"],
        ["10:24", "Mika 提交 v1，等待你回答两个问题"],
      ],
    },
  ];
  g.messages = [
    {
      who: "me",
      text: "@Atlas 做一张夏日旅行横幅，保留富士山和红色列车。定稿前给我看。",
      time: "10:20",
    },
    {
      who: "a0",
      text: "@Scout 确认取景地，@Echo 拟标题，@Mika 合成横幅。定稿前请 @林一 确认。",
      time: "10:21",
      plan: "rail",
    },
    {
      who: "a3", time: "10:22", topic: "rail", collaboration: true,
      text: "@Mika 定在河口湖。富士山放右侧，湖面上方给标题留白。",
    },
    {
      who: "a2", time: "10:22", topic: "rail", collaboration: true,
      text: "@Mika 标题先用「夏日漫游」，副标题是 A journey by rail。",
    },
    {
      who: "a1", time: "10:23", topic: "rail", collaboration: true,
      text: "@Echo 收到。@Atlas 我会用红色列车串起前景，左边留给标题。",
    },
    {
      who: "a1",
      text: promptText("cover"),
      time: "10:24",
      result: "rail",
      v: 1,
    },
  ];
}
seedGroup();
const demoGroup = JSON.stringify(initial.groups[0]);
function copyDemoGroup() {
  const copy = JSON.parse(demoGroup);
  copy.id = uid();
  const task = copy.tasks[0];
  const oldId = task.id;
  task.id = uid();
  for (const m of copy.messages) {
    for (const key of ["plan", "topic", "result"]) {
      if (m[key] === oldId) m[key] = task.id;
    }
  }
  return copy;
}

// The two assignments share a chat. Only explicit dependencies hold a step back.
function collaborationDemo() {
  const g = group("orbit-team", "Orbit 研发协作", "~/Projects/Orbit", [0, 4, 5, 3, 1]);
  Object.assign(g, freshGroup(), { mode: "host" });
  const work = (id, title, goal, owner, layout, steps) => ({
    id, title, goal, owner, layout, lead: g.lead, kind: "text", state: "running",
    mode: "host", time: "10:19", memory: [], versions: [], prep: [],
    history: [["10:16", "Atlas 已在群里分配任务"]],
    steps: steps.map(([by, name, result, after, done]) => ({ by, name, result, after, done })),
  });
  const sdd = work("sync-sdd", "群消息同步 SDD", "定义跨端消息同步、断线重连和验收场景。", "a4", "plan", [
    ["a0", "确定同步范围", "覆盖同账号跨端同步，离线期间的消息在重连后补齐。", null, true],
    ["a4", "设计同步接口", "按会话和上次同步位置拉取增量消息。", 0],
    ["a4", "补写重连策略", "重连时从上次确认的位置续传，按消息 ID 去重。", 1],
    ["a5", "核对验收用例", "验证切换设备、网络中断和重复收件。", 2],
  ]);
  sdd.history.push(["10:17", "Atlas 已确定同步范围"]);
  const research = work("chat-study", "群聊体验调研", "分别观察消息提醒、移动端布局和长列表体验。", "a3", "parallel", [
    ["a3", "对比消息提醒", "区分直接提及、群通知和普通未读。"],
    ["a1", "调研移动端布局", "小屏优先保留消息正文，次要操作按需展开。"],
    ["a1", "整理截图标注", "标注标题栏占用和输入框遮挡的位置。", 1],
    ["a1", "对比深色模式", "比较提及高亮与普通消息的可读性。", 2],
    ["a4", "测试长列表滚动", "验证向上加载历史消息时阅读位置是否稳定。"],
  ]);
  g.tasks = [sdd, research];
  g.messages = [
    { who: "me", time: "10:15", text: "@Atlas 规划一份群消息同步的 SDD。另外请大家并行调研群聊体验，各自把发现发到群里。" },
    { who: "a0", time: "10:16", plan: sdd.id, text: "同步范围定了。@Nova 先写接口，再补重连策略，最后 @Pico 核对验收用例。" },
    { who: "a4", time: "10:17", topic: sdd.id, collaboration: true, text: "@Atlas 我先定义增量拉取接口。@Pico 重连策略写好后我会叫你。" },
    { who: "a5", time: "10:17", topic: sdd.id, collaboration: true, text: "@Nova 收到，验收时我会重点看重复消息和断线补发。" },
    { who: "a0", time: "10:18", plan: research.id, text: "@Scout 对比消息提醒，@Mika 看移动端布局，@Nova 顺便测一下长列表。三边可以同时开始。" },
    { who: "a3", time: "10:18", topic: research.id, collaboration: true, text: "@Mika 我在对比几款产品的提醒方式，你那边也帮我留意一下小屏上的 @ 提醒。" },
    { who: "a1", time: "10:19", topic: research.id, collaboration: true, text: "@Scout 好，我先看窄屏布局，接着标注截图，再对比深色模式。" },
  ];
  return g;
}
// Match only the original, unused placeholders in a previously saved workspace.
// A changed name, path, membership, conversation or work item makes it user data.
const retiredGroups = {
  g1: ["Orbit 产品设计", "~/Projects/Orbit", "a0,a4,a1,a5", "群聊的移动端布局已经整理好，可以一起看看了。"],
  g2: ["每周灵感收集", "~/Notes/Inspiration", "a3,a1,a2", "这周整理了 6 个有意思的交互案例。"],
  g3: ["品牌内容编辑部", "~/Projects/Brand", "a2,a3,a5,a1", "新一期的主题是城市里的自然。"],
  g4: ["开发协作小组", "~/Projects/Orbit", "a4,a5", "请确认下一轮的验收范围。"],
};
function unusedPlaceholder(g) {
  const ref = retiredGroups[g.id];
  return ref && g.name === ref[0] && g.path === ref[1] && g.members.join() === ref[2]
    && g.lead === g.members[0] && g.mode === "manual" && !g.tasks.length
    && !g.notes.length && !g.sources.length && g.messages.length === 1 && g.messages[0].text === ref[3];
}
function includeCollaborationDemo(state) {
  state.groups = state.groups.filter((g) => !unusedPlaceholder(g));
  if (!state.groups.some((g) => g.id === "orbit-team")) state.groups.unshift(collaborationDemo());
  if (!state.groups.some((g) => g.id === state.current)) state.current = "orbit-team";
}
