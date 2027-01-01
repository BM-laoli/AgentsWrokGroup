# Orbit P2 · 群聊调度实验

[核心架构文档索引](docs/README.md) · [调度系统专题](docs/scheduler/README.md) · [ResearchMiniDemo 设计](docs/mini-demo.md) · [验证结果与边界](docs/verification.md)

若旧版服务仍在 8765 运行，可在此目录启动[独立研究版](http://127.0.0.1:8766/)。本机研究版默认使用 DeepSeek Flash。

```powershell
.venv\Scripts\python.exe -B -X utf8 webapp.py --research --port 8766
```

研究版启动时只读加载 `.data/profiles/deepseek.sqlite3` 中保存的地址、模型和 Windows 当前用户 DPAPI 加密凭据。本机使用 `https://api.deepseek.com` 和 `deepseek-flash`。修改配置后需重启。若此文件不存在，页面使用研究库自己的配置。显式指定 `--use-main-profile` 才会以原库覆盖上述配置。首次运行会在 `.data/research/` 创建独立数据库和桌宠源码副本，后续保留聊天历史与工程修改。真实请求会发送相应上下文及工具结果给所选模型，可能产生费用。

[Pi 适配器](01-pi-runtime/index.mjs)仅对 DeepSeek 官方地址的 `deepseek-flash` 使用 [JSON 输出](https://api-docs.deepseek.com/guides/json_mode/)、关闭思考并将温度设为 0，以稳定单步动作格式。回复仍需通过本地结构和权限校验。

在 Windows 双击 [打开演示.cmd](打开演示.cmd)，或打开已启动的[本机页面](http://127.0.0.1:8765/)。右上角点 **模型配置**，填写 Base URL、API Key 和模型 ID。点「测试连接」检查模型能否按约定回复，再点「保存配置」。

- 服务需兼容 OpenAI 流式 Chat Completions。Base URL 可填 `https://你的服务地址/v1` 或完整的 `/chat/completions` 端点。公网使用 HTTPS，本机地址也可使用回环 HTTP。
- 默认三位 Agent 共用一组模型配置，成员也能通过 `profile` 指定独立配置库。测试连接只发一次问候，不附会话。保存配置本身不会请求模型。聊天按当前配置发送近期上下文，可能产生费用。换供应商后若不想提供旧记录，请先点「新对话」。
- 单人派单创建一个独立任务，多人分工按分支和汇总分别创建任务，每项最多 18 次模型调用。「停止」中断后续接力，已发出的请求仍可能计费。未配置、请求失败、接收人无效时会显示提示，没有模拟模型兜底。

## 用配置新增 Agent

将下面的对象加入 [agents.json](agents.json) 的 `agents` 数组。启动时可用 `webapp.py --agents 路径` 或 `Scheduler(store, registry=load_registry(path))` 指定完整名单。运行中由宿主显式调用 `scheduler.reload_agents(path)` [重载配置](orbit/reload.py)，支持新增成员、修改空闲成员定义和调整并发容量。已有群的成员范围保持不变。热重载不允许删除成员、更换已有 ID 或更改 profile 绑定。

```json
{
  "id": "Iris",
  "role": "代码复核",
  "prompt": "检查当前文件，只报告能从文件中核实的问题。",
  "mode": "Plan",
  "tools": ["read_file"],
  "capacity": 1
}
```

- 只有 `id` 和 `role` 必填。默认允许消息交接，执行槽为 1，不授予工具权限。模式默认 `Edit`，操作仍受声明的权限限制。`Plan` 最多允许读取，须有 `read_file` 或显式开启 `plan_read`。后者只在 Plan 模式生效。
- `tools` 可选 `read_file`、`edit_file`、`write_file`、`run_tests`。`skill` 可选 `engineering` 或 `timer-check`。`mcp` 可绑定 `["measure"]`。Skill 不会授予工具权限。`profile` 指向已有的本地 Orbit 配置库，相对路径按名单文件所在目录解析，密钥留在库内。
- 需要并行派单时，为统筹成员设置 `dispatch_members`，列出至少两位其他成员 ID。该成员可在首轮向指定的整组成员拆单，收齐后由自己汇总。已有群保留原成员范围，注册新成员不会自动加入已绑定的群。
- 用 `GET /api/status` 的 `agents` 核对名单。新会话可向 `POST /api/submit` 提交 `{"at":"Iris","text":"请复核当前文件"}`。实际派单会调用已配置模型。演示页面仍保留原有快捷选项。

离线验证可运行 `.venv\Scripts\python.exe -B -X utf8 -m unittest tests.test_registry tests.test_agent_runtime_config` 和 `node --test tests/agent_runtime.test.mjs`。

## 上下文与记忆

宿主可以在已有调度器的事务里维护约定。指定 `thread` 时只写当前工程的这个群，省略时写入同库、同工程各群共享的项目记忆。请只保存可以交给对应成员和模型的内容。

```python
from orbit import memory

with scheduler.tx() as db:
    memory.put(db, root, "交付格式", "附上复测步骤", thread=thread)
    memory.put(db, root, "构建环境", "使用项目内的 .venv")
    notes = memory.entries(db, root, thread=thread)
```

同一个范围内用相同的键更新，正文最多 1500 字符。用 `memory.remove(db, root, "交付格式", thread=thread)` 删除。宿主显式写入，普通消息和工具输出不会自动存入记忆。

- **读取权限**　每个 Agent 可独立设置 `read_group_memory`、`read_project_memory`，默认均为 `true`。关闭某一项可阻止该范围的记忆注入，群内已公开的消息仍按原有规则可见。
- **执行快照**　每个新 Run 入队时在同一事务保存选中的条目。交接、委派和新分支按接收成员重新取值。重试、恢复和重启沿用原快照，关闭权限后不会再注入相应记忆。修改或删除只影响后续新 Run。旧库升级时已有 Run 的记忆为空。
- **上下文预算**　群和项目各取最近 64 条候选，根据当前派单的关键词、中文相邻字和版本号排序。记忆整条选取，紧凑 JSON 最多 3000 字符。与最近 30 条消息的发送人和正文共用 14000 字符预算。优先保留当前任务，较早的长消息只取首尾，最多 1024 字符。触发消息原样保留，单条超限时允许突破预算。系统提示和工具结果另计。SQLite 原始消息保持完整。

离线复验可运行 `.venv\Scripts\python.exe -B -X utf8 -m unittest tests.test_group_memory tests.test_project_memory tests.test_context tests.test_memory_runtime`。选择与压缩均使用本地规则。

## Planner 主 Agent 自主规划

在已有 `Scheduler` 上通过 [planner](orbit/planning/planner.py) 提交短工程目标。预览只读取本地状态，不派单、不调用模型。普通聊天和手工定义的任务图仍走原入口。

```python
goal = "修复计时误差并运行测试"
options = dict(leader="Atlas", root=root, filename="tomato_potato.py", max_repairs=1)
draft = scheduler.planner.preview("team", goal, **options)
print([(n["node_id"], n["agent_id"], n["depends_on"]) for n in draft["nodes"]])
```

需要实际执行时调用 `scheduler.planner.submit("plan-1", "team", goal, **options)`，用 `scheduler.collaboration.describe("plan-1")` 查看执行结果。提交时根据当时的成员和负载重新生成计划。已启动的工作线程会按正常配置调用模型。重复提交相同请求会返回原回执。

多文件工程可将 `filename` 换成 `filenames=["src/a.py", "src/b.py"]`。未点名文件的修改操作作用于整份列表，测试按 Python 文件分别运行。宿主把每个工具步骤绑定到一个文件。可选 `dependencies={"src/b.py": ["src/a.py"]}` 指定先后顺序。返工沿用失败测试的相对路径和版本。

- **拆解与选人**　[本地规则](orbit/planning/decompose.py)识别分析、读取、编辑、测试，支持“然后”和“同时”等连接词。目标最多 512 字符，可拆为 8 个工作步骤，另加一次汇总。无法明确识别的请求只作无工具分析。[成员选择](orbit/planning/select.py)先检查群范围、主 Agent 的委派名单、在线状态和实际工具权限，再按职责、Skill、负载和成员 ID 选择。
- **执行与汇合**　[生成的任务图](orbit/planning/build.py)复用原有队列、上下文、文件锁和 SQLite 恢复机制。所有分支和返工共享预算，默认 18 次决策。主 Agent 收齐末端结果后汇总一次。
- **动态调整**　[宿主](orbit/planning/execution.py)核对本轮测试回执、提交版本和退出码。测试失败且确实使用了上游修改时，可派原编辑成员修复，完成后自动复测。每个测试默认允许 1 轮返工，可设 0 到 2 轮。单独要求测试不会授权修改。版本失效、权限不足或达到上限时阻止后续汇总。
- **返工与汇总**　[返工诊断](orbit/planning/diagnostics.py)从 unittest 回执提取至多 4 个失败用例及可识别的数值断言差异，不转发堆栈和任意日志。自动返工后，[宿主](orbit/planning/report.py)按实际写入版本和测试回执生成事实行，可补充识别出的 Python 函数和简单增量变更。主 Agent 可以排列事实行。若正文不匹配，宿主直接发布核验结果，消息的 `summary_source` 标记为 `host`，无需再次调用模型。
- **离线改派**　宿主用 `scheduler.set_online("A", False)` 标记离线。Planner [重新选择成员](orbit/planning/reassign.py)时检查群范围、委派范围和工具权限。尚未执行的普通步骤可在排队时或依赖满足时改派，需要审批的操作按新成员重新申请。已开始执行或已由人工确认分工的步骤保留原负责人。

离线验证使用临时工程、本地决策脚本和真实文件读写与测试子进程，不连接模型服务。

```powershell
.venv\Scripts\python.exe -B -X utf8 -m unittest tests.test_planner_decompose tests.test_planner_select tests.test_planner_build tests.test_planner_adjust tests.test_planner_runtime
```

## 人机协作与权限

[审批接口](orbit/human.py) 供本机可信宿主调用。Planner 选中的成员或统筹人处于 `Plan` 模式时，先等人工批准分工。成员本人仍遵守原有只读限制。`Chat` 仅讨论，不能调用工具或发起分工。默认执行模式是 `Edit`，也可写作 `Agent`。

成员配置中的 `access` 可填 `readonly`、`workspace`（默认）、`full` 或自定义对象。例如开发成员配置 `"tools": ["read_file", "edit_file"], "access": {"write": "ask"}` 后，修改文件须另行申请。自定义规则默认允许已声明的读取，其他未配置能力禁止。`can_request: false` 会阻止需要申请的操作。任何批准都不能增加成员未声明的工具。

- 用 `scheduler.human.pending("team")` 查询待办。先核对目标、成员和文件，再由用户选择请求 ID。聊天内容不会触发批准。
- 用 `scheduler.human.revise("team", request_id, "保留原有接口")` 修订待批计划。分工保持不变，补充要求传入后续步骤，旧 ID 失效。
- 用 `scheduler.human.decide("team", request_id, "approve")` 批准当前计划或单次操作。工具请求还可选 `"task"`，只在同一计划、成员、文件和操作范围内复用。等待工具授权时，独立分支仍可执行。
- 选择 `"reject"` 会取消计划或阻止相应工具步骤。拒绝工具后可用 `scheduler.human.retry("team", request_id)` 发起新检查。停止计划会撤销待办。

普通会话和并行子任务共用 `human.pending`、`human.decide`。待批时 Run 进入 `waiting_approval`，释放执行槽，其他分支可以继续。SQLite 暂存原工具参数和本轮观察结果，审批列表与事件不返回该快照。重启后仍可审批。批准后从原操作继续，已消耗的决策预算不会重复扣除。选择 `task` 仅对同一任务、同一成员和相同操作范围生效。

普通会话工具被拒后，用 `scheduler.human.retry("team", request_id)` 在原任务重新申请，再用新请求 ID 审批。主动停止任务会使申请失效。并行子任务的申请标明任务和分支，拒绝或取消后不会按成功结果汇总。

## 成果与验收

[验收接口](orbit/acceptance.py) 独立于工具审批。宿主显式提交已完成的普通任务或 Planner 计划。提交成功后进入待审核，签收只记录在本地，不发布文件或向外发送消息。

```python
v1 = scheduler.acceptance.submit("team", "task-1")
scheduler.acceptance.decide("team", v1["id"], "reject", note="补充复测结果")
scheduler.submit("task-2", "team", "Byte", "补充复测结果", root=root, rework_of=v1["id"])
# 等待 task-2 完成后再提交成果。
v2 = scheduler.acceptance.submit("team", "task-2", replaces=v1["id"])
scheduler.acceptance.decide("team", v2["id"], "approve")
versions = scheduler.acceptance.history("team", "task-1")
```

创建返工任务时，`scheduler.submit` 和 `scheduler.planner.submit` 都用 `rework_of` 绑定本群已退回的版本并传递退回意见。提交成果时 `replaces` 必须匹配这条绑定，旧任务或无关任务不能事后补挂。重复提交同一来源不会生成新版本。

用 `scheduler.acceptance.pending("team")` 查看待审核版本。只允许当前群的最新待审核版签收或退回。纯文本成果保留最终回复，内容由人判断。Markdown、TXT 的新建或编辑以及 JSON 的编辑使用宿主写入回执，Python 文件仍需对应版本的测试通过回执。提交和签收时均复核文件版本。旧的 `acceptance.release` 仍只标记技术验证通过。

离线验证可运行 `.venv\Scripts\python.exe -B -X utf8 -m unittest tests.test_lineage tests.test_parallel_approval tests.test_planner_reassign tests.test_chat_approval tests.test_file_delivery tests.test_registry_reload tests.test_rework_flow`。

## 当前研究计划

[P2 调度架构与工程复用](SchedulerArchitecture.md) 汇总了 Web 与 Python 入口、恢复规则、全批次验证记录，以及修复后通过真实 Flash 复验的 4 项场景。

**目标**　让 P2 现有入口持续复用 [Scheduler](orbit/scheduler.py) 的调度能力。研究以单机、单库、单调度进程为边界。保留现有 Python 调度、SQLite 状态和 Pi 执行分工。

| 步骤 | 范围 | 完成条件 |
| --- | --- | --- |
| 1 · 已核对入口 | [Web 服务](webapp.py)已用同一个 Scheduler 处理单派、并行分工、停止和订阅。动态容量、身份配置和条件分支沿用 Python 接口。 | 入口只提交请求、读取状态。排队、锁、预算和依赖由调度器及其现有模块管理。 |
| 2 · 已验证完整流程 | [同群单派、双人分工与重连](tests/test_scheduler_flow.py)使用 P2 本地 Web 服务和临时 SQLite 库。全局和 Byte 各限一个执行槽。 | Byte 等锁时，Byte 的独立任务和 Pico 分支均完成。重发未重复派单，等锁和重连未多扣预算。解锁后继续原工具调用，Atlas 收齐结果后只汇总一次。重连前后的 Web 事件与数据库逐条一致。 |
| 3 · 已验证故障恢复 | [成员离线与缺失](tests/test_member_recovery.py) 11 项、[R09 和 R11](ResearchMiniDemo.md#日常本地验证) 29 项和 12 项均在本地通过。 | 离线让出锁排位，上线重查版本。重启后，缺失成员的任务退出活跃队列并记录一次复核原因。其他成员仍能读取同一文件，恢复注册后旧编辑未重放，无遗留锁。 |

**收尾条件**　优先查现有用例和执行记录，只补缺少的断言或能复现的缺陷。以上行为验证通过就结束本轮。默认本地验证，不调用模型。暂不启动 B 系列产品迭代，不扩展多进程调度或新增框架。

## 试试不同的分工

在输入区选择成员或在句首 @。连续发送独立需求可观察并发。下例中第三条需要第二条的结果，请等 Pico 将结果发到群里后再发。

> @Atlas 桌宠休眠后计时不准。我们还没收集日志，先告诉我缺什么信息。

> @Pico 刚才电脑休眠了 60 秒，倒计时只走了 18 秒。请测误差，必要时请合适的人分析。

> @Byte 基于刚才的结果，给我一段 Python 伪代码，先不要再找别人。

当你点名 Atlas 时，也可以直接要求「请同时给 Byte 和 Pico 分派独立工作。Byte 提出倒计时设计建议，Pico 用测量工具检查休眠 60 秒只扣 18 秒的误差，两人提交后由你汇总」。Atlas 可选择并行派单、单人交接或直接回答。并行时，分支和汇总分享最初的调用预算。正文里的名字不会自动触发派单。

## ResearchMiniDemo · 当前调度方式

选择 **Byte + Pico** 可同时派发两份独立工作。分别填写开发和验收需求，按需勾选「两份结果齐全后，由 Atlas 汇总」。每位成员看到自己的工作说明。任一必需分支被取消或执行失败，汇总会被阻塞。汇总完成表示收到了回复，业务验收条件由宿主单独指定。

群消息属于会话，每个 Task 有独立的调用预算和目标工程。Agent 每接到一次派单就有一个 Run。交接时旧 Run 变为 `handed_off`，派单消息和下一位成员的 Run 同时提交。回复林一只结束当前任务。一项任务当前只允许一个活跃 Run，多个任务可以并行。

- **排队**　Web 默认 Byte 3 个槽、Pico 2 个、Atlas 1 个，同一成员跨会话共享上限。可在启动时用 `--global-limit 3` 进一步限制所有成员合计并发数。直接创建 Python Scheduler 时未指定容量的成员默认为 1。SQLite 写事务内检查容量，优先级相同时按就绪顺序领取。普通任务被高优先级任务超过三次后优先执行。模型和工具在事务外执行。
- **上下文**　[任务存储](orbit/tasks.py)按当前派单的事件序号定位触发消息。除本任务历史外，只带入任务提交前已结束的同群同工程任务的公开消息及兼容的旧聊天消息。并行任务的工具记录不会作为另一个任务的上下文。工具内容仍可能被 Agent 主动写入公开消息。
- **等锁**　同一路径允许并发读，写入独占。工具等锁时 Run 进入 `waiting_lock`，让出成员和全局执行槽。锁可用后重新排队，领到槽才继续原工具调用。等待不消耗模型预算，版本过期的编辑必须重读。Pico 复制源码快照后释放锁，测试结果仅对应快照版本。锁只在本进程内生效。
- **界面**　任务标签 T 后面的数字是首次派单的事件序号，可能跳号。任务栏可单独停止。已发出的请求可能继续计费，已开始的工具操作允许完成。关闭页面、切换会话只会断开订阅。停止中的任务直到执行返回才释放容量。
- **接口**　页面使用 `POST /api/submit` 收到任务编号后继续接单，`GET /api/watch/{thread}?after={seq}` 返回增量事件和该群活跃任务快照。活跃任务清空后本次订阅结束。旧接口 `POST /api/run` 仅流式返回对应请求的记录。相同 request_id 和相同载荷可重放。单项取消使用 `POST /api/stop`。
- **多人分工**　`POST /api/dispatch` 接收 `thread`、`request_id`、`targets`（成员 ID 到工作说明的映射）及可选的 `join`（汇总成员 ID）。回执包含 `plan_id` 和初始任务列表。整组停止时向 `/api/stop` 发送 `{"request_id":"分工编号","plan":true}`。跨群成员设置、问题编号、动态分支和条件汇合由 [Python 宿主接口](ResearchMiniDemo.md#r07-和-r08-如何配合)提供。
- **恢复**　首次启动在一个事务内迁移旧版 runs 表。旧版一条接力记录映射为一个 Task 和一个 Run，无法拆回已经结束的各次交接。无派单记录的历史不会触发执行。重启后无法保留内存中的工具调用。没有写入风险且有剩余预算的 Run 从原派单重新执行，可能已写入的 Run 进入 `review`。编辑已留下写入意图时会核对文件版本。一个数据库只允许一个调度进程。

### 分批复验

架构开发阶段默认做本地回归。R01 至 R11 均可直接指定批次，不需要配置模型。R09 和 R10 检查重启、请求重放、预算、工具权限和回执。R11 在临时工程中执行 12 个组合场景，包括进程中断、双页面状态校验和 60 项跨群压力测试。面板场景需要本机安装支持无头模式的浏览器。

```powershell
.venv\Scripts\python.exe -B -X utf8 -m unittest tests.test_scheduler_flow tests.test_member_recovery
.venv\Scripts\python.exe -B -X utf8 -m tests.batches R09 R10
.venv\Scripts\python.exe -B -X utf8 -m tests.batches R11
.venv\Scripts\python.exe -B -X utf8 -m unittest tests.test_scheduler
```

### 可选的真实模型验收

[真实模型复验](LiveVerification.md)使用临时工程和临时会话库。下列命令会产生费用。R09 至 R11 默认使用独立 Flash 配置，只有 RUN-010 和 RUN-026 的双供应商场景额外读取原库配置。R11 强制核对 Flash 地址和模型名。压力场景单独包含 60 项任务，正常路径共 120 次模型调用。状态面板场景会启动隔离的无头浏览器。缺少配置时测试会失败。旧的九项集成实测也已切换到 Flash，使用 `tests.live` 入口选择场景。

```powershell
.venv\Scripts\python.exe -B -X utf8 -u -m tests.batches --live R01 R02
.venv\Scripts\python.exe -B -X utf8 -u -m tests.batches --live R03 R04
.venv\Scripts\python.exe -B -X utf8 -u -m tests.batches --live R05
.venv\Scripts\python.exe -B -X utf8 -u -m tests.batches --live R06
.venv\Scripts\python.exe -B -X utf8 -u -m tests.batches --live R07 R08
.venv\Scripts\python.exe -B -X utf8 -u -m tests.batches --live R09
.venv\Scripts\python.exe -B -X utf8 -u -m tests.batches --live R10
.venv\Scripts\python.exe -B -X utf8 -u -m tests.batches --live R11
.venv\Scripts\python.exe -B -X utf8 -u -m tests.live --live web_join competing_edits
```

R01 至 R08 逐项校验官方 DeepSeek Flash 地址和模型，禁用模型接口自动重试。各批单次上限依次为 6、42、29、40、354、56、31、30 次，重跑另计。R05 中的 QUE-029 含 300 个任务和 3 个探针，每组 10 个任务，组内峰值上限 3。R06 的上限已计入崩溃测试子进程的 8 次请求。R07、R08 使用真实路由与任务图，Flash 负责消息决策、选择分支或根据宿主记录作判断。[批次目录](ResearchMiniDemo.md)列出验证边界。下列命令只查看清单，不产生调用。

```powershell
.venv\Scripts\python.exe -B -X utf8 -m tests.batches
.venv\Scripts\python.exe -B -X utf8 -m tests.batches R02 --list
```

## 运行和存储

[Web Components](web/app.js) 接收 [Python Web 服务](webapp.py) 实时返回的消息、决策和工具事件。[PythonAgent](orbit/agent.py) 通过 [Pi SDK](01-pi-runtime/index.mjs) 请求模型。模型返回结构化 JSON，宿主校验动作和接收人，再由[SQLite 调度器](orbit/scheduler.py)投递。接口只需支持文本流。[Pi AI 接口说明](https://github.com/earendil-works/pi/blob/main/packages/ai/README.md)

Pico 有[计时 Skill](skills/timer-check/SKILL.md) 和 [MCP 测量工具](orbit/pet_server.py)。工具用传入的休眠与扣时秒数计算差值，结果回给同一位 Agent 再判断。工具不监控真实桌宠。

目标工程为 [workspace/TomatoPotato](workspace/TomatoPotato/)。Byte 可通过 write_file 在工程根目录新建 .py、.md、.txt 文件，写入后读回核对。新建时不覆盖同名文件。Byte 可先用 read_file 读取当前工程的 tomato_potato.py，再以 edit_file 精确替换片段，源文件版本改变时须重读。工程读取得到的源码会发给当前配置的模型。群聊保存读写回执及版本号。

Pico 通过 run_tests 启动独立 Python 进程，运行 [延长 5 分钟验收套件](orbit/pet_suite.py)。测试从当前磁盘源码提取 extend 方法，在替代状态对象上验证待机、暂停和运行，静态检查菜单引用。只支持该项功能的固定测试，没有开放任意命令或全量 GUI 自动化。失败时由模型根据 Skill 和输出决定退回对象，复测成功可直接告知用户。

双击 [启动桌宠.cmd](workspace/TomatoPotato/启动桌宠.cmd) 运行已有桌宠，须安装 Python 和 PyQt5。右键开始、暂停、继续、重置或退出，左键拖动。

[SQLite 存储](orbit/store.py) 使用 `.data/orbit.sqlite3`。配置、会话消息和调用记录在重启后保留。每次请求按任务范围选取最多 30 条上下文记录，合计约 14,000 字符以内，优先保留本次触发消息。点「历史对话」切换，点「新对话」单独开始。聊天内容以明文保存在本机，不要把密钥粘贴在消息中。

Windows 用[当前用户 DPAPI](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata) 加密密钥后保存。不可用时仅保留在服务进程内存。页面不回显已保存的密钥，更换服务地址时必须重新输入。「清除配置」保留聊天记录。数据目录未纳入 Git。

## 开发复验

Python 3.11、mcp 1.30.0、Node ≥ 22.19、两个 Pi 包 1.12.0。新环境先准备 uv、Node 和 npm，首次双击启动时会安装目录内依赖。测试使用临时数据库和本机的模型端点替身，不需要真实密钥。

```powershell
.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -v
$nodeExe = .venv\Scripts\python.exe -B -c "from orbit.agent import node; print(node())"
& $nodeExe --test 01-pi-runtime/index.test.mjs
```

## 产品需求与推进计划

查看 [P1 与 P2 能力盘点](P1-P2.md)及[按批次整理的需求与验收清单](P1-P2-matrix.md)。B01 至 B10 是建议的产品迭代，R01 至 R11 继续用于调度回归。
