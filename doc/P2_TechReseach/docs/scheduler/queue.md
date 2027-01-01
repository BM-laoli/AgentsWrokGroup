# 任务队列、并发容量与调用预算

[文档首页](../README.md) · [调度总览](README.md) · [等待与续跑](waits.md)

**一个任务被接收后，还要满足就绪、身份可用和容量充足三个条件，才会交给工作线程。** 排查卡住的任务时，先看它在哪个阶段，增加执行槽只对容量不足有效。

## 1　队列里存了什么

[Scheduler.submit](../../orbit/scheduler.py) 在一个写事务里校验请求号、工程和收件人，记录触发消息、`tasks`、`runs`、`run_policy` 及本次上下文快照。重发已成功提交的同号同参请求会返回原会话，不会排第二次。依赖未满足的单派进入 `waiting_dependency`，其他单派取得 `ready_seq` 并进入 `queued`。

有三个容易混淆的顺序。

| 字段 | 含义 | 例子 |
| --- | --- | --- |
| `events.seq` | 整个数据库的事件顺序 | 客户端从最后一条完整事件之后续读 |
| `runs.trigger_seq` | 本轮以哪条消息作为触发和上下文边界 | 父任务收到回信后，触发消息变为回信 |
| `run_policy.ready_seq` | 最近一次进入就绪队列的顺序 | 等锁任务被唤醒后取得新的就绪号，再参加排序 |

[queue_policy.full](../../orbit/queue_policy.py) 在配置 `queue_limit` 时按成员统计等待中的 Run。已就绪、等依赖、等回复、等文件锁、等审批和退避都计入，正在运行的不计入。单派入队前发现队列已满会拒绝本次请求，事务回滚。容量恢复后可以用原请求号重试。已接收的挂起任务恢复时不会因队满再被拒绝。还没生成 Run 的待批计划也不占用这份配额。

### 一个 Run 的常见状态变化

```mermaid
stateDiagram-v2
    [*] --> queued : 可直接排队
    [*] --> waiting_dependency : 有外部依赖
    waiting_dependency --> queued : 依赖满足
    queued --> running : 领取成功
    running --> waiting_lock : 文件锁冲突
    waiting_lock --> queued : 锁就绪
    running --> waiting_reply : 等待指定回复
    waiting_reply --> queued : 回信匹配
    running --> waiting_approval : 工具申请
    waiting_approval --> queued : 授权通过
    running --> backoff : 可重试错误
    backoff --> queued : 到期
    running --> stopping : 执行中取消
    stopping --> stopped : 结束执行
    running --> handed_off : 交给下一位成员
    running --> done : 本轮完成
    running --> failed : 无法继续
    running --> review : 外部效果待核实
```

图中只跟踪一个 Run。`handed_off` 后的下一位成员使用新的 Run。还没有创建 Run 的图节点和计划审批由[任务图](collaboration.md)管理。取消等待项和重启时的额外状态变化见[等待篇](waits.md)与[恢复篇](recovery.md)。

## 2　一次领取怎么保证不超额

`Scheduler.start` 为各成员的初始槽创建工作线程。每个线程先清除自己的唤醒信号，再检查队列，没有可领项时等待信号或下一个重试时刻。这样，即使新任务在检查和休眠之间到达，通知也能被观察到。

`claim → _claim → _take → queue_policy.take` 是一次领取的主要路径。

1. `_claim_guard` 串行处理领取和提交结果不明确的情况。`tx()` 使用进程内写锁及 SQLite `BEGIN IMMEDIATE`。领取前先处理可恢复的锁请求和已到期的退避任务。
2. 检查成员在线状态和模型配置的冷却期。按稳定 ID 统计各群中的 `running + stopping`，同时检查可选的 `global_limit`。
3. 选取一条就绪记录，改为 `running`，将 `generation` 加一，并复查成员与投递资格。事务结束后才运行模型和工具。
4. 任务挂起或结束时唤醒其他可用工作者。执行中的取消先进入 `stopping`，等返回并结算后才释放容量，以免实际并发超过上限。

例如使用 [agents.json](../../agents.json) 中 Byte 3、Pico 2、Atlas 1 的配置，另设全局上限 4。若两个群的 Byte 分别占用 2 和 1 个槽，Pico 占用 1 个，第四项 Byte 工作和新到的 Atlas 工作都要等。若 Pico 先释放槽，Atlas 可以领取，Byte 仍受自身上限限制。若 Byte 有一项转入 `waiting_lock`，其他 Byte 工作也能竞争空出的名额。不同成员之间没有严格的全局先到先得承诺。

## 3　谁排前面，优先级能插队几次

[queue_policy.take](../../orbit/queue_policy.py) 只在同一成员的 `queued` 集合内排序。通常按优先级从高到低，同优先级取较早的 `ready_seq`。每次被更晚入队且优先级更高的任务超过，会增加自己的 `overtaken`。累计 3 次后进入保护集合，集合内按就绪顺序领取。

单槽示例中，低优先级 L 先就绪，随后连续到达 H1 至 H4。若它们一直都在等待，领取顺序为 **H1 → H2 → H3 → L → H4**。高优先级也不能抢占已经执行的工作。保护只作用于当前就绪队列，不能为离线、未解锁或上游未完成的任务承诺等待时长。

`set_capacity(name, count)` 接受 1 至 32 的整数。扩容会补工作线程并唤醒队列，缩容让在途任务自然完成。例如从 3 降至 1，旧任务剩 1 个时仍不能补位。暂停领取用 `set_online(name, False)`。Planner 中可安全改派的步骤另见[规划与改派](../planner.md)。

## 4　执行槽与调用预算分别结算

| 场景 | 槽位和预算的变化 |
| --- | --- |
| 同一任务普通交接 | 前一 Run 结束，下一 Run 新建，继续使用 `tasks.remaining` |
| Agent 主动拆单 | [from_member](../../orbit/collaboration.py) 把根任务剩余预算分给分支及汇总人。分配成功后根余额归零 |
| 宿主固定分工或任务图 | 可指定 `shared_budget`。Planner 计划始终带共享预算，返工和复测也消耗它 |
| 发起模型决策 | `execute.publish` 收到 `busy` 时，在同一事务扣任务预算和适用的计划预算。任一不足则一起回滚 |
| 等待与重试 | 尚在等待模型响应时占槽。同进程恢复已发起的工具操作无须重新决策。发出新的模型请求时重新计预算 |

[run_limits.py](../../orbit/run_limits.py) 处理调用上限、退避和交接循环。遇到 429 时，共用同一服务地址和凭据的配置可共享冷却期。若已有写入风险，不能把整轮视作普通无副作用重试。模型预算是宿主准入计数，供应商账单应单独核对。

## 如何验证

- [R02](../../tests/test_r02.py) 的 QUE-002、008、009、026 覆盖补位、争抢最后一槽、同项竞争和丢失唤醒风险。
- [R04](../../tests/test_r04.py) 的 QUE-004、007、018、019 覆盖跨群共享、双重上限和取消的提交边界。
- [R05](../../tests/r05_policy.py) 的 QUE-021 至 025、027 至 030 覆盖优先级、动态容量、满队列、离线、退避与压力。等锁补位见 [QUE-012](../../tests/test_r05.py)。
- [BIZ-002](../../tests/flash_business.py) 的预算为 11，首轮编辑与说明用 3 次，首次测试与反馈用 2 次，返工与复测再用 5 次，最后汇总用 1 次。宿主的审批和签收不消耗模型预算。
