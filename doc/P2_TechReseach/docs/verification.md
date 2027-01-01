# 验证记录与适用边界

[文档首页](README.md) · [调度系统](scheduler/README.md) · [MiniDemo 设计](mini-demo.md)

**按三类证据读结果。** 本地批次检查调度状态和文件操作，真实 API 批次检查模型参与时的执行情况，BIZ 场景检查六个系统接在一起能否交付。三者覆盖范围不同，不能相加得出业务场景数。

## 1　本地调度回归

**2027-01-01 本地全量回归通过 185/185 个场景，208 项检查均通过，失败、错误和跳过均为 0。** 完整运行耗时 263.146 秒，未调用模型。

[场景原表](../tests/scheduler_cases/)共 185 个编号。[批次清单](../tests/batches.json)把每个编号分配给唯一批次。[catalogue 与 load_batch](../tests/batches.py) 分别核对编号归属和可执行测试映射。一个场景可能需要多项检查，因此下表有两列计数。

| 批次与测试入口 | 场景 | 检查 | 验证重点 |
| --- | ---: | ---: | --- |
| [R01](../tests/test_r01.py) | 2 | 4 | 触发消息保留，同群不同任务的上下文隔离 |
| [R02](../tests/test_r02.py) | 9 | 9 | 同群多任务、领取竞争、接力、补位、预算 |
| [R03](../tests/test_r03.py) | 4 | 7 | 工程隔离、同文件互斥、过期版本重读 |
| [R04](../tests/test_r04.py) | 9 | 9 | 跨群共享容量、全局上限、取消与异常隔离 |
| [R05](../tests/test_r05.py) | 13 | 13 | 等待让槽、优先级、公平性、扩缩容和队满处理 |
| [R06](../tests/test_r06.py) | 31 | 33 | 读写锁、路径别名、死锁、租约与写入中断 |
| [R07](../tests/test_r07.py) | 22 | 33 | 多人投递、问题与答复绑定、跨群身份 |
| [R08](../tests/test_r08.py) | 28 | 33 | 任务图、动态依赖、汇合与局部返工 |
| [R09](../tests/local_r09.py) | 29 | 29 | 崩溃恢复、重复提交、旧回执、订阅与存储故障 |
| [R10](../tests/local_r10.py) | 26 | 26 | 模型协议、预算、工具权限、Skill、MCP |
| [R11](../tests/local_r11.py) | 12 | 12 | 跨模块竞争、恢复、组合故障与压力 |
| **总计** | **185** | **208** | **所有场景编号均已映射** |

**本次回归中的一次修正**　首轮 208 项中，REC-019 在执行故障注入前发生了参数错误。此前汇总接口增加了可选的 `repair_facts` 参数，[本地故障注入入口](../tests/local_r09_harness.py#L297) 仍使用旧签名。只对齐了测试入口参数，保留原断言。[原用例](../tests/local_r09.py#L238)先单独通过，随后完整重跑 R01–R11，结果如上。

**两个组合场景的实际观测**

- [E2E-008](../tests/r11_subscriptions.py#L65) 使用两个 HTTP 订阅端，共重连 5 次，每端读到 17 条事件。三个分支最终只派发一次汇总。
- [E2E-012](../tests/r11_subscriptions.py#L158) 在两个群各完成 30 个任务。Byte、Nova、Pico 的并发峰值分别为 3、2、1。观察到 99 次领取、32 次读取、20 次快照测试、8 次独占写入，写入标记 8 个且互不重复，遗留锁请求和跨群私有消息泄漏均为 0。领取次数包括恢复后的再次领取，不能当作任务数或 API 请求数。

## 2　补充检查

本次另跑了 **211 项 Python 检查和 6 项 Node.js 检查，全部通过**。按测试方法 ID 核对，211 项与上面 208 项没有重复。不同检查可以验证同一个行为。这里按实际检查数记录，不另增业务场景编号。

| 分组 | 检查数 | 代表性证据 |
| --- | ---: | --- |
| Agent Runtime | 19 | [运行中重载名单](../tests/test_registry_reload.py)、[工具范围](../tests/test_agent_runtime_config.py) |
| 上下文与记忆 | 26 | [消息选择和压缩](../tests/test_context.py)、[入队快照与恢复](../tests/test_memory_runtime.py) |
| Planner | 58 | [多文件执行](../tests/test_planner_runtime.py)、[离线改派](../tests/test_planner_reassign.py)、[失败差异](../tests/test_planner_diagnostics.py)、[汇总核验](../tests/test_planner_report.py) |
| 人机协作与权限 | 36 | [普通会话](../tests/test_chat_approval.py)、[并行分支授权](../tests/test_parallel_approval.py) |
| 成果与验收 | 23 | [文件回执](../tests/test_file_delivery.py)、[返工版本关联](../tests/test_lineage.py)、[跨模块送审](../tests/test_rework_flow.py) |
| 调度集成 | 49 | [单槽、锁等待与重连](../tests/test_scheduler_flow.py)、[成员变更](../tests/test_member_recovery.py)、[任务图接入](../tests/test_collaboration.py) |
| Node.js | 6 | [消息收件人、工具、记忆和分工协议](../tests/agent_runtime.test.mjs) |

这些本地检查没有调用模型。涉及决策的本地测试可以使用预设动作，文件、数据库和进程按用例实际操作。是否用真实模型，应看单独的实测记录。

## 3　真实 API 与综合业务场景

### 如何读不同轮次的 185 条记录

- [早期批次记录](../LiveVerification.md#L39)首轮 174/185，调整和定向复验后累计 185/185。部分用例调整了输入或测试代码。R10 的 RUN-010 和 RUN-026 还使用第二供应商。
- [后续调度轮次](../SchedulerArchitecture.md#L88)记录了首轮 178/185，原样复测后累计 181/185。该文另列[第二次全量与定向验证](../SchedulerArchitecture.md#L159)，该次全量剩 4 项，修复后仅复验 E2E-003、DAG-009、MSG-003 和 DAG-007，4/4 通过。
- **现有证据不能证明当前版本在一次真实 API 全量运行中 185/185 通过。** 下列业务场景只覆盖各自的路径。本次整理没有新增付费请求。

### 两条业务流程

两次最终验证均在 P2 原工程内使用临时工程、临时数据库和真实 DeepSeek Flash。并发峰值为 1，网络自动重试为 0。审批和签收由测试宿主调用真实接口。

| 路径 | 结果 | 能从记录确认的关键事实 |
| --- | --- | --- |
| [BIZ-001 正常交付](../tests/flash_business.py#L68) | 7 次调用，17.153 秒 | 成员热加载，等待授权时独立分支可推进，项目记忆驱动修改，群记忆中的工单号进入汇总，测试从 2/4 到 4/4 |
| [BIZ-002 修复后复验](../tests/flash_business.py#L110) | 11 次调用，17.074 秒 | 失败版本被拦截。两条断言差异进入返工请求。原节点复测 4/4，实际修改、群消息和签收结果一致 |

[BIZ-002 的前后对照](../LiveVerification.md)值得单独阅读。首次运行已经签收了正确文件，但最终报告却称计时逻辑未改。修复后的复验中，草稿没有通过逐行核对，宿主用真实执行记录发布最终正文。该结果证明了校验机制能起作用，不能据此判定模型草稿当时是措辞不符还是事实错误。

### 并发与故障的证据来自哪里

[真实压力记录](../LiveVerification.md#L68)中，QUE-029 分 30 组，每组 10 项，另有 3 个探针。270 项完成、30 项按预设注入交付异常，检查的是终态、事件唯一性和容量回收。E2E-012 两群各 30 项，观察到 Byte、Nova、Pico 峰值为 3、2、1，8 次追加产生 8 个不同标记。两项均属于受控实验，不能推导生产吞吐量或可用性承诺。

## 4　最小复核步骤

在 P2 根目录运行。首行只列分类和映射。第二行只跑等待与恢复，第三行覆盖一个完整的单槽 Web 场景。最后一行运行全部本地调度批次。

```powershell
.venv\Scripts\python.exe -B -X utf8 -m tests.batches
.venv\Scripts\python.exe -B -X utf8 -m tests.batches R05 R06 R09
.venv\Scripts\python.exe -B -X utf8 -m unittest tests.test_scheduler_flow
.venv\Scripts\python.exe -B -X utf8 -m tests.batches R01 R02 R03 R04 R05 R06 R07 R08 R09 R10 R11
```

复核剩余边界时，优先查看[故障点与恢复动作](scheduler/recovery.md)以及[成果校验](acceptance.md)。只有需要重新观察模型行为时才使用[真实业务入口](../tests/flash_business.py)。真实调用会产生费用，批次的 `--live` 与本地运行要分开记录。
