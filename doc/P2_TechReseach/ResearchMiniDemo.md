# ResearchMiniDemo 调度实验

[原始场景](tests/scheduler_cases/)共 185 条。每条编号在[批次清单](tests/batches.json)中只出现一次。R01 至 R11 的 185 个编号全部通过本地验证。部分编号有多项测试，R01 至 R10 共执行 196 项，R11 执行 12 项。真实模型结果单列在[复验记录](LiveVerification.md)中。QUE-029 的逐项事件核对已经在全部 300 项任务和 3 个探针上完成实测。

| 批次 | 条数 | 本批验证内容 | 可执行入口 |
| --- | ---: | --- | --- |
| R01 | 2 | 同群任务上下文隔离，裁剪后仍保留原始派单 | [test_r01.py](tests/test_r01.py) |
| R02 | 9 | 单槽与三槽、同群独立任务、并发领取、预算、唤醒、交接与重放 | [test_r02.py](tests/test_r02.py) |
| R03 | 4 | 跨工程工具隔离、同文件排队、过期版本重读、独立文件并行 | [test_r03.py](tests/test_r03.py) |
| R04 | 9 | 跨群容量、全局上限、同时补位、异常隔离和单项取消 | [test_r04.py](tests/test_r04.py) |
| R05 | 13 | 独立身份、等待让出容量、优先级、动态扩缩与背压 | [test_r05.py](tests/test_r05.py) |
| R06 | 31 | 读写锁、路径别名、循环等待、锁租约与写入恢复 | [test_r06.py](tests/test_r06.py) |
| R07 | 22 | 多目标消息、去重、明确回复关系与跨群身份 | [test_r07.py](tests/test_r07.py) · [消息路由](orbit/routing.py) |
| R08 | 28 | 任务依赖、动态分支、汇合、局部返工与取消传播 | [test_r08.py](tests/test_r08.py) · [任务图](orbit/dag.py) |
| R09 | 29 | 持久化提交边界、故障注入、断线重连与多次恢复 | [本地恢复测试](tests/local_r09.py) · [进程与临时库](tests/local_r09_harness.py) |
| R10 | 26 | 预算、模型协议、工具权限、Skill 与 MCP | [本地运行时测试](tests/local_r10.py) · [测试环境](tests/local_r10_case.py) |
| R11 | 12 | 跨模块竞争、取消、恢复、面板一致性、跨群压力 | [本地组合测试](tests/local_r11.py) · [测试环境](tests/local_r11_harness.py) |

## 日常本地验证

R01 至 R11 默认运行本地测试。需要触发决策时使用本地测试输入，数据库、文件、进程和网络断开由测试环境控制。默认入口阻止当前测试进程启动 Pi 模型桥接程序。R11 的崩溃子进程也禁用模型入口和配置库读取。

```powershell
.venv\Scripts\python.exe -B -X utf8 -m tests.batches R05 R06
.venv\Scripts\python.exe -B -X utf8 -m tests.batches R07 R08
.venv\Scripts\python.exe -B -X utf8 -m tests.batches R09 R10
.venv\Scripts\python.exe -B -X utf8 -m tests.batches R11
.venv\Scripts\python.exe -B -X utf8 -m unittest tests.test_lock_integration
.venv\Scripts\python.exe -B -X utf8 -m unittest tests.test_scheduler
.venv\Scripts\python.exe -B -X utf8 -m unittest tests.test_collaboration.CollaborationTests
.venv\Scripts\python.exe -B -X utf8 -m unittest tests.r06_locks
```

## 架构定型后的综合验收

[真实模型复验记录](LiveVerification.md)列出实际请求、工具回执和已知边界。在本目录执行以下命令。第一条只列出场景和优先级。带有 `--live` 的命令会产生真实调用费用。

```powershell
.venv\Scripts\python.exe -B -X utf8 -m tests.batches --live R01 R02 R03 R04 R05 R06 R07 R08 R09 R10 R11 --list
.venv\Scripts\python.exe -B -X utf8 -u -m tests.batches --live R01 R02
.venv\Scripts\python.exe -B -X utf8 -u -m tests.batches --live R03 R04
.venv\Scripts\python.exe -B -X utf8 -u -m tests.batches --live R05
.venv\Scripts\python.exe -B -X utf8 -u -m tests.batches --live R06
.venv\Scripts\python.exe -B -X utf8 -u -m tests.batches --live R07 R08
.venv\Scripts\python.exe -B -X utf8 -u -m tests.batches --live R09
.venv\Scripts\python.exe -B -X utf8 -u -m tests.batches --live R10
.venv\Scripts\python.exe -B -X utf8 -u -m tests.batches --live R11
```

这些实测使用临时工程、临时数据库和只读模型配置。模型决策经过 Python、Node.js 和 Pi SDK。进程退出、数据库故障、网络异常和并发放行顺序由测试控制。协议解析器的负例直接输入非法数据。常规测试发现不触发付费请求。

## 本轮验证的协作边界

1. 单人派单产生一个 Task。多人分工按就绪步骤分别派单。一次交接结束当前 Run，在同一 Task 下新建一个 Run。执行预算沿交接链递减。并行分支之间不共用工具结果。
2. 每个 Agent 可以拥有多个执行槽。一个数据库内同一身份跨群共享容量。等待中的模型请求仍占用执行槽。停止运行中的任务会拦截迟到的模型决策。
3. [锁管理器](orbit/locks.py)允许同一文件并发读，写入独占，后到的读者等待已排队的写者。多文件请求一次申请全部路径。租约、超时与写入前校验只约束本进程接入该管理器的工具。其他进程仍能修改磁盘文件。
4. [集成测试](tests/test_room.py)让两个 Byte 任务同时读取同一旧版本，验证其中一个重读并合并后各自交给 Pico。另一个测试在同群提交五项工作，检查三项执行、两项排队、单项取消、断开订阅后补位、增量恢复和独立回放。

## 等待文件锁后如何恢复

1. 工具遇到冲突时，[调度器](orbit/scheduler.py)把 Run 记为 `waiting_lock`，释放成员和全局执行槽。原工作线程可以领取其他任务。[暂停的工具调用](orbit/continuations.py)在内存中保留模型决策、调用编号、已读版本和工具结果。无需轮询模型。
2. 锁可用时，通知把 Run 改为 `queued`。它保留文件队列中的位置，重新竞争执行槽。领到槽后才执行工具。取消等待或恢复失败会撤销预留，后续写者可继续执行。
   - 调用 `set_online(name, False)` 时，[挂起的工具](orbit/continuations.py)让出尚未领取的文件锁排位，保留调用和已读版本。正在持锁的操作照常结束。重新上线后，原 Run 先领取执行槽，再按当时的顺序重新申请文件锁。已取消的任务不会恢复。
3. 修改前再次核对版本。若其他任务已提交变更，工具返回重读提示，模型需要按新版本重新编辑。等待和唤醒本身不扣预算，模型重新决策才扣预算。LCK-034 默认让 Pico 实际等待 30 秒，同时反复读取任务快照。
4. 进程重启后内存中的工具调用会丢失。没有写入风险且仍有预算的 Run 从原派单重新执行。已记录编辑写入意图的 Run 核对文件摘要并进入 `review`，避免重复提交。新建文件从发出写入决策起保守处理，异常重启需复核。

[组合验证](tests/test_lock_integration.py)串联 QUE-012 和 LCK-032。Byte 三个槽处理五个任务，T2 等待 T1 的写锁，T4 补位，T4 完成后 T5 也能开始。T2 恢复时发现旧版本已失效，重读后保留两次修改。该验证提前覆盖 E2E-001 的核心路径，编号仍留在 R11。

R05 的优先级、队列上限、动态容量、上下线、显式依赖和回信使用 Python 调度接口。单成员容量为 1–32，缩容不打断执行中的工作。适配器可通过 `RetryableError` 请求退避。R10 还会识别模型接口的暂时性错误。

**重启时成员缺失**　调度器按稳定 ID 核对未结束任务的执行人、分工归属、委派关系和仍需答复的对象。若所需成员已不在注册表里，相关 Run 进入 `review` 并记录原因，退出活跃队列。可能写入的工作保留版本核对，恢复注册后也不会自动重做。尚未派发的步骤若在就绪时缺少执行人，记录该步骤失败，依赖它的必需汇合受阻，独立分支仍可完成。

运行 `.venv\Scripts\python.exe -B -X utf8 -m unittest tests.test_member_recovery` 可单独检查[成员离线和重启恢复](tests/test_member_recovery.py)。这些本地测试不调用模型。

R05 整批最多 354 次请求。QUE-029 单独占 303 次，300 个任务按每组 10 个提交，组内最多 3 个并发，清空后再提交下一组。每组第 10 项在模型返回后注入交付故障。最后提交 3 个探针，核对所有执行槽都能重新领取任务。

## R07 和 R08 如何配合

本轮两个批次各通过 33 项本地测试。另有 15 项[协作集成测试](tests/test_collaboration.py)覆盖 SQLite 队列、重启、并发提交、成员撤销和汇合。测试通过本地输入驱动调度器，未请求模型。

在[研究版](http://127.0.0.1:8766/)选择「Byte + Pico」，给 Byte 填写「解释如何用截止时间计时」，给 Pico 填写「休眠 60 秒，计时器只扣 18 秒，测量误差」。勾选 Atlas 汇总。一个用户消息产生两份投递，每个分支只收到自己的工作说明。两份结果提交后，Atlas 的汇总步骤才进入执行队列。可从任务栏停止单个任务或整组分工。

- **身份与消息**　[路由模块](orbit/routing.py)按群绑定工程、成员 ID 和显示名。同名歧义需要指定 ID。排队期间更名保留原身份，移出群会使投递失效。收件人来自结构化参数，日志、引用和状态通知不会触发派单。宿主用 `question_id`、`reply_to`、群、任务、版本和对端身份匹配问题与答复。
- **成员变更**　分工映射的键和执行中的交接目标使用成员 ID。手动按显示名寻址可传 `["@开发"]`，派单时解析为固定 ID。更名不改变已绑定的汇总人。用 `work.configure` 移除成员时，同一事务内撤销本群未完成投递，终止排队任务，把执行中的任务标为停止中。锁预留在提交后释放。重新入群不会恢复这些任务，其他群的同一身份继续工作。已提交的文件修改会保留。
- **Atlas 主动分工**　用户直接点名 Atlas 且群内有 Byte、Pico 时，如果初始预算至少有 4 次调用，Atlas 可以用 `dispatch` 一次提交两份独立工作。剩余预算分配给两个分支和 Atlas 汇总。两个收件人回复 Atlas 时分别登记结果，最后一份回执触发一次汇总。分支和汇总不能再拆分。普通消息仍按单目标协议交接。
- **派单与汇合**　[调度接入](orbit/collaboration.py)将群消息、投递、步骤领取和入队写入同一个 SQLite 事务。步骤的每次尝试对应一个独立的调度 Task，可包含多轮交接。图内业务步骤由 `graph_id + node_id` 唯一标识。重试会更换 `attempt_id`，保留原步骤和旧结果。汇合只选取符合条件的产物，固定引用对应尝试。最后两个分支同时结束也只创建一个汇总任务。
- **依赖变更**　追加或修订节点时检查当前群成员资格，越群分工会整批回滚。手动分工和 Atlas 发起的分工都按已保存的依赖关系收集直接发给汇总人的结果。通过 `dag.depend` 追加的指定评审必须通过，即使其他评审已满足 `quorum`。返工依据历史输入快照确定哪些步骤要重做，包括已经让出执行槽的步骤。取消的步骤仍保留当时读取的版本。
- **验收与取消**　页面的汇总条件是收到两份正常结束的分支回复，回复可以报告缺陷。需要检查交付条件时，宿主用 `requires` 或 `maximum` 验证 JSON 结果，用 `quorum` 指定所需成功数。可选步骤要显式标记 `optional`。返工沿已消费的输入传播失效。取消整组会撤销尚未完成的投递，阻止迟到结果唤醒下游。已执行的文件写入保留。

以下 Python 示例使用已创建的 `scheduler` 和宿主指定的工程 `root`。默认自动封版。需要根据结果追加步骤时，传入 `auto_seal=False`，随后在 `with work.change("PET") as db` 中调用 `dag.branch`、`dag.wait_for`、`dag.revise` 等方法，最终调用 `dag.seal(db, "PET")`。该上下文将任务图变化同步到真实队列，回调内只做本地决策。

```python
from orbit import dag

work = scheduler.collaboration
receipt = work.plan("PET", "G1", "准备计时方案", [
    dict(node_id="S", agent_id="Byte", prompt="设计计时方案"),
    dict(node_id="T", agent_id="Pico", prompt="列出验收边界"),
    dict(node_id="I", agent_id="Atlas", prompt="整合方案和验收边界", depends_on=["S", "T"]),
], root=root)
status = work.describe("PET")
```

[跨批次联调](tests/test_collaboration.py)另测重复提交、整组回滚、跨群同名、移出群、动态增加依赖、单槽父子任务、失败重试、取消与汇合前重启。真实 Pi 和 MCP 联调使用本机模型端点替身。

## R09 和 R10 的恢复规则

R09 的 29 项和 R10 的 26 项通过统一入口联跑，无跳过。R09 在临时库中中断子进程，通过[本机 HTTP 测试](tests/local_r09_web.py)验证断线、重订阅与锁竞争。R10 使用[本地协议输入](tests/local_r10_protocol.py)、[临时工程](tests/local_r10_tools.py)和 [MCP 标准输入输出子进程](tests/local_r10_mcp.py)。RUN-026 使用两套临时配置验证并发隔离。本轮没有向真实供应商发请求。

- [提交与重放](orbit/scheduler.py)按请求编号和原始参数识别重试。新提交会单独保存初始预算，消耗预算后仍可按原参数找回任务，修改预算会触发冲突。升级前没有初始预算记录的旧任务保留原有比对方式，不从剩余额度倒推初始值。
- 每次领取增加执行代次。领取事务失去提交确认时，下一位领取者先核对数据库中的执行身份和状态。已提交的任务沿用原代次，已回滚的任务重新领取。过期或错投的回执不能扣费、派单或结束新尝试。页面按最后一个完整事件的序号恢复订阅。
- [存储层](orbit/recovery.py)在运行中只打开现有数据库。原文件被移走时，调度器和历史页面报告存储不可用。启动时检测到数据库损坏或任务表存在但历史表丢失会停止启动，保留原文件。
- 磁盘写入可能已经生效时，调度器保留回执或写入意图，转入 `review` 等待核对。MCP 追加后断线也走这条路径。只要本次任务的任一轮进入过写入阶段，后续请求失败或返回值未通过验收时，[任务图](orbit/collaboration.py)就会停止自动重派该步骤。只读任务仍按配置重试。
- [运行时](orbit/agent.py)每次只接受一个动作，拒绝重复字段、未知工具和不合法的收件人。实际使用工具前重新检查权限。只读模式限制可用工具，Skill 加载与 MCP 调用分开记录。
- [模型调用限制](orbit/run_limits.py)支持按成员绑定配置。临时失败默认最多重试两次，分别退避 1 秒、2 秒。429 按同一地址和凭据共享冷却时间，并遵守服务端指定的更长等待时间。认证失败直接结束。重试仍扣调用预算。
- 宿主给 `dispatch` 或 `plan` 传入 `shared_budget` 可限制整张任务图的调用总数。子任务预算和共享预算在同一个写事务内扣减。相同方向和正文在产物版本及有效工具结果都没有变化时，第三次交接被拦截。
- 在验收节点声明 `test_revision` 后，任务图与发布环节共用[回执校验](orbit/acceptance.py)。先取任务最后一次测试事件，再核对任务、Run、执行代次、调用编号、文件路径、版本、完整性及退出码。当前尝试未完成测试时不能沿用旧成功记录。任务图校验指定快照，发布前还会核对磁盘版本。

## R11 组合验证

本轮通过统一入口执行 12 项，全部通过，无跳过。压力测试中两个群各完成 30 项。Byte、Nova、Pico 实际并发峰值分别为 3、2、1。32 次文件读取、20 次快照测试和 8 次日志追加全部成功。8 个标记各写入一次，结束时没有遗留的持锁者或等待者。120 次动作选择由本地测试代码执行，模型调用为 0。

本地入口与[真实模型入口](tests/test_r11.py)共用场景和验收断言。本地成员根据任务消息和真实工具回执选择下一步。调度器、SQLite、文件锁、临时工程写入、测试子进程和本机 HTTP 服务都参与执行。

| 编号 | 检查内容 | 主要判据 |
| --- | --- | --- |
| [001、006、007、009](tests/r11_contention.py) | 三槽补位、跨群写入中断、多槽恢复、局部取消 | 已生效写入不会重做，等待者先重读，取消不影响其他任务 |
| [002、003](tests/r11_workflows.py) | 父子任务委派与循环等待 | 检查点可见，父任务恢复后重读。10 秒后定位阻塞双方与文件，保留提交中的锁 |
| [004、005、010](tests/r11_workflows.py) | 独立返工、快照验收、超时重试 | 只有当前版本的有效结果能产生一次发布就绪通知，过期回执只用于诊断 |
| [008](tests/r11_subscriptions.py) | 提交后断线、双端重发与分支乱序完成 | 三个分支各执行一次，只汇总一次，两个页面的事件一致 |
| [011](tests/r11_contention.py) | 两个状态面板与页面刷新 | 比对七项任务的实际状态，文件锁和依赖等待均不占用执行槽 |
| [012](tests/r11_subscriptions.py) | 两群共享工程，交替向三个成员投递 | 核对 SQLite 领取顺序、各成员并发峰值、日志写入、群内私有消息和剩余锁 |

008 的两个 HTTP 订阅端合计重连 5 次，各自收到相同的 17 条事件。012 的两个群各自初次订阅后，分别在 12、24、36、48 项收到工具结果时重连一次，全部结束后再重连一次。每群合计 5 次重连。

最后一次本地联跑耗时 56.922 秒，其中 012 耗时 19.91 秒。该次记录了 99 次执行槽领取，包括 60 次首次领取和 39 次等锁后的恢复。恢复次数随竞争时序变化。每项任务只有一份最终结果，同一时刻最多一位日志写入者。

[锁与取消回归](tests/test_lock_integration.py)覆盖父任务停止时一并取消委派子任务，以及同一执行记录连续等待不同文件的情况。收到唤醒时，调度器核对当前锁申请。存储故障导致唤醒写库失败时，工作线程恢复后重新核对就绪状态。取消操作先提交数据库，再释放锁预留。

[委派重放回归](tests/test_scheduler.py)覆盖委派已提交但确认丢失的情况。调度器先核对父执行记录、子任务编号、目标文件和初始预算，再决定是否创建子任务。相同请求取回原记录，只预留一次预算。旧委派没有初始预算时仍按冲突处理。

## 批次维护

每批交给独立子 Agent，提供本批编号、相关源码和接口。R01 至 R08 的本地入口为 `tests/test_rNN.py`，R09 至 R11 使用 `tests/local_rNN.py`。主用例使用 `test_que_001_说明` 这类名称，辅助回归测试不占原始编号。批次命令会检查原始编号的遗漏和重复，指定批次未完全映射或存在跳过项时返回非零。

映射数量表示有对应的可执行用例。每批使用的模型、故障注入方式和复验范围见[实测记录](LiveVerification.md)。
