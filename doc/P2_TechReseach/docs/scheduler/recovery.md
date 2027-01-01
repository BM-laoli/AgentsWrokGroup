# 持久化、幂等与故障恢复

[文档首页](../README.md) · [调度总览](README.md) · [等待与续跑](waits.md)

Byte 已经改了文件，Pico 还没收到验收消息。重启后该让谁继续？

**交接事务已提交，就由 Pico 接手。若 Byte 仍是 `running` 且留有写入标记，重启后就转入 `review`，既不重写文件，也不代发验收消息。** SQLite 能恢复已提交的调度状态，无法接续进程内的调用，也无法让外部写入随数据库一起回滚。

## 1　一个运行库只允许一个调度器

[`Scheduler.__init__`](../../orbit/scheduler.py#L45) 在运行库的绝对路径后加上 `.owner`，得到锁文件路径。调度器用独立的 SQLite 连接在锁文件上执行 `BEGIN EXCLUSIVE`，持锁直到关闭。另一实例争用时立即收到 `Conflict`。正常关闭或进程被强制终止后，锁随连接释放。即使 `.owner` 文件还在，新实例也能取得锁。[双进程竞争测试](../../tests/local_r09.py#L222)检查了争用、强退和再次接管。

运行库本身按事务加锁。[`Scheduler.tx`](../../orbit/scheduler.py#L181) 先用进程内的 `_writer` 让写线程排队，再以 `BEGIN IMMEDIATE` 开启事务。模型调用在事务外执行。启动时，[`tasks.prepare`](../../orbit/tasks.py#L46) 升级表结构，`active_task` 唯一索引限制每个任务最多有一个活跃 Run。[`recover`](../../orbit/scheduler.py#L109) 在同一事务内完成恢复。[扫描中途退出](../../tests/local_r09.py#L186)时，状态和事件一起回滚，下次启动重新扫描。

## 2　请求幂等和领取确认

客户端在首次发送前生成并保存 `request_id`。[`submit`](../../orbit/scheduler.py#L278) 把用户消息、任务、首个 Run 和调度策略一起提交，再唤醒成员。[响应丢失](../../tests/local_r09_web.py#L39)时用原编号和原参数重发，换编号会创建新任务。

调度器按编号核对消息、会话、工程、文件和调度参数。预算比对用的是[初始额度](../../tests/test_scheduler.py#L68)，即使已经消耗了一部分，原请求仍然匹配。匹配就返回原会话并[再次唤醒工作线程](../../tests/local_r09.py#L305)，参数冲突则由 Web 接口[返回 409](../../tests/local_r09_web.py#L89)。

领取时，[`take`](../../orbit/queue_policy.py#L66) 将状态改为 `running`，同时递增 `generation`。若[领取确认丢失](../../tests/test_scheduler.py#L83)，[`_claim`](../../orbit/scheduler.py#L352) 在内存中保留领取信息，下次先查库，已提交就沿用原代次，已回滚才重新领取。

重启后再次领取同一个 Run 时，`run_id` 不变，`generation` 递增。[`claim_state`](../../orbit/recovery.py#L51) 还核对成员、触发消息、会话、工程和文件，防止[过期或错投的回执](../../tests/local_r09.py#L238)扣减预算、发布消息或结束新一轮执行。

## 3　故障点与恢复动作

启动时先检查成员。除 `stopping` 外，涉及[未注册成员](../../tests/test_member_recovery.py#L146)的活跃 Run 转入 `review`。随后按 `ready_seq` 扫描 `running`、`stopping` 和 `waiting_lock`。对于 `queued`，有 `human_turns` 审批快照的记录跳过这轮扫描，其余只检查有写入标记或预算耗尽的记录。等待依赖、回信、审批和退避的任务仍需满足各自的唤醒条件。

处理顺序是先看停止请求，再看写入标记，最后看剩余预算。`wrote=1` 表示可能发生过写入，不能证明写入成功。

| 故障点 | 证据 | 动作 |
| --- | --- | --- |
| [首次入队前崩溃](../../tests/local_r09.py#L20) | 用户消息、任务和运行记录均未提交 | 用原编号重发，按新请求入队 |
| [停止后进程退出](../../tests/local_r09.py#L171) | `stopping` 已提交 | 优先转为 `stopped`，保留已发生的操作 |
| [创建文件前退出](../../tests/local_r09.py#L103) | 已提交 `write_file` 决策，`wrote=1` | 即使找不到新文件也转 `review` |
| [文件替换后崩溃](../../tests/test_r06.py#L110) | 留有 `write_intent`，交接未提交 | 核对绑定文件的版本，转入 `review`，不重复替换 |
| [模型调用中断](../../tests/local_r09.py#L64) | `running` 未标记写入，调用前已扣预算 | 有余额则原 Run 回到 `queued`，[耗尽则转为 `failed`](../../tests/local_r09.py#L84)，已扣预算不退 |
| [等锁时进程退出](../../tests/test_r06.py#L103) | `waiting_lock` 未标记写入且有余额 | [重新入队](../../orbit/queue_policy.py#L50)并取得新的就绪序号，原生成器已丢失 |
| [交接事务中途退出](../../tests/local_r09.py#L140) | Atlas 仍为 `running`，没有写入标记，库里没有给 Byte 的消息 | 交接整体回滚，有余额时由 Atlas 重新执行 |
| [交接提交后未唤醒](../../tests/local_r09.py#L152) | Byte 为 `handed_off`，Pico 为 `queued` | 只调度 Pico，保留 Byte 的修改 |

执行中遇到存储错误，若进程仍在运行，工作线程会在存储恢复后调用 [`_settle_storage_failure`](../../orbit/scheduler.py#L783) 重查代次和状态，保留已经提交的交接。[交接提交前磁盘写满](../../tests/local_r09.py#L274)的用例中，原记录仍为 `running` 且没有写入标记，工作线程将它转为 `failed`，同号重发只能取回这次失败的结果。

若[启动检查](../../orbit/store.py#L66)发现库损坏，或任务表还在却[缺失事件表](../../tests/local_r09.py#L383)，服务会拒绝启动。此时要保留原库，从备份恢复。

## 4　文件替换后丢失回执的时间线

1. [REC-011](../../tests/local_r09.py#L114) 中，Byte 要把默认时长从 25 分钟改成 30 分钟。文件替换前，[`intent`](../../orbit/continuations.py#L36) 把路径、原版本 `previous` 和预期版本 `expected` 写入 `write_intent`。[`publish`](../../orbit/scheduler.py#L622) 将事件和 `wrote=1` 一起提交。
2. [`_replace`](../../orbit/engineering.py#L192) 调用 `os.replace`。测试子进程在[替换成功后立即退出](../../tests/local_r09_harness.py#L303)，磁盘已有新内容，库里还没有编辑回执。
3. 重启时，[`_review_write`](../../orbit/scheduler.py#L154) 查找该次运行最后一条写入意图或写文件决策。只有最新记录是意图且路径与宿主绑定的文件一致，才核对磁盘内容的[版本摘要](../../orbit/engineering.py#L34)并追加 `write_recovered`。版本不符或读取失败时 `confirmed` 为假。
4. 这次版本匹配，`confirmed` 为真，Byte 的 Run 仍转入 `review`。**版本吻合只说明核对时的文件内容符合预期。** 即使[编辑回执已经提交](../../tests/local_r09.py#L128)，仍需人工确认剩余工作。只有 [`_deliver`](../../orbit/scheduler.py#L567) 将交出方状态、交接消息和接收方记录一起提交，Pico 才有任务可领。

## 5　外部服务写入后断连怎么办

MCP 服务可能已经追加了记录，调用方却没收到有效回执。[`append_timer`](../../demo.py#L200) 先记录带 `call_id` 的写入意图。[发送后断连](../../tests/local_r10_mcp.py#L160)时，[`TimerMCP.call`](../../orbit/capabilities.py#L89) 抛出 `UnknownEffect`，调度器将本次运行转入 `review`，不自动重发。此时应按 `call_id` 核对服务端记录。

**`review` 是 Run 的终态，重启不会自动续跑。** 排查时以 `runs.state` 和错误事件为准。[`stream`](../../orbit/scheduler.py#L825) 发出的 `done` 只表示事件流结束。运行状态为 `failed`、`review` 或 `stopped` 时，客户端同样会收到它。
