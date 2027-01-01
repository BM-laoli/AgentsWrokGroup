# 执行槽与等待恢复

[文档首页](../README.md) · [调度总览](README.md) · [故障恢复](recovery.md)

**Byte 在等写锁，还能处理别的任务吗？** 能。调度器提交 `waiting_lock` 状态后，等锁的 Run 就不再占用成员和全局执行槽。锁就绪时，原 Run 先回到 `queued`，重新取得执行槽后才继续文件操作。

[`Scheduler._take`](../../orbit/scheduler.py#L377) 只把 `running` 和 `stopping` 计入并发。正在停止的任务仍占槽，直到执行结束。排队和等待中的任务仍属[活动任务](../../orbit/tasks.py#L7)，若设了 `queue_limit`，它们会计入成员的[等待上限](../../orbit/queue_policy.py#L26)。

## 时间线 · 锁已就绪，为什么还要排队

[写锁竞争测试](../../tests/test_r06.py#L121) 把 Byte 的并发上限和全局上限都设为 2。

1. R1 和 R2 读到同一版 `tomato_potato.py`。测试先持有该文件的写锁，再让 R1、R2 依次申请写入。两个 Run 都进入 `waiting_lock`。
2. R3 占用一个空槽，创建 `tray.py`。此时原文件仍被锁住，R1 和 R2 都没有占用工作线程。
3. 测试释放写锁。R1 重新占槽，修改 `pause` 后释放锁。测试暂缓 R1 的回复，使 R1 和 R3 都处于 `running`。R2 的锁申请已就绪，两个槽却都在用，所以 R2 停在 `queued`。
4. R1 完成，R2 取得槽。[`invoke`](../../orbit/engineering.py#L38) 在锁内比较先前读到的版本与当前版本，拒绝旧编辑。测试让 R2 重读后再改 `reset`，最终保留两处修改。

## 等锁期间为什么不用轮询

[`turn_steps`](../../demo.py#L42) 记录工具决策和 `call_id`，再用 `yield` 交出文件操作。遇到竞争时，[`hold`](../../orbit/locks.py#L278) 先通过回调记录 `waiting_read` 或 `waiting_write`。前者表示等待读锁，后者表示等待写锁，两者在 `runs.state` 中都对应 `waiting_lock`。

调度器通过 `dispatch` 传入挂起函数。发生冲突时，该函数抛出 `_Suspend`，让线程退出尚未执行读写的工具调用。[`Continuations.turn`](../../orbit/continuations.py#L34) 按 `run_id` 在内存中保存生成器、操作和锁申请 `Ticket`。[`Scheduler.execute`](../../orbit/scheduler.py#L724) 先提交等待状态，再注册回调。

工作线程可以领取其他任务。空闲时，[`worker`](../../orbit/scheduler.py#L799) 调用 `Event.wait` 等通知。若有重试、冷却或委派检查，它会在最早的期限到达时醒来，无需反复试锁。脱离调度器直接调用 `hold` 时，遇到竞争仍会阻塞调用线程。

[`LockManager._schedule`](../../orbit/locks.py#L113) 按登记顺序处理冲突申请。同一文件可并发读，后来的读不能越过排队的写。解锁后，符合条件的申请变为 `ready`，只保留排队位置，尚未取得租约。锁管理器[退出互斥区后执行回调](../../orbit/locks.py#L143)，每个锁申请最多通知一次。即使[先解锁再注册回调](../../tests/test_lock_integration.py#L236)，就绪通知仍会送达。

回调进入 `lock_ready`。[`_resume_locks`](../../orbit/scheduler.py#L471) 先核对当前锁申请的信号。[`resume`](../../orbit/queue_policy.py#L50) 只把仍处于 `waiting_lock` 的 Run 改为 `queued`，并分配新的 `ready_seq`。[上次等待的迟到通知](../../tests/test_lock_integration.py#L41) 无法提前唤醒下一次等待。若回调写库时遇到 `StorageError`，调度器设置 `_recheck_locks`，让工作线程[下次领取时复查](../../tests/test_lock_integration.py#L59)。

同一调度器再次领取这个 Run 时，`run_id` 不变，`generation` 递增。`hold` 核对原申请的 Run、路径和读写模式，通过 [`LockManager.claim`](../../orbit/locks.py#L209) 领取租约。操作结束后先释放锁，再把结果送回生成器。[单槽测试](../../tests/test_r05.py#L12) 核对了编辑决策、等待和回执共用一个 `call_id`。等锁和恢复原操作都不重复扣减预算，后续的模型决策仍要消耗预算。

## 其他等待由谁唤醒

下表列出 `runs.state` 的其他等待状态。整份计划在派发前等审批时，可能还没有对应的 Run。

| 运行状态 | 进入条件 | 恢复条件 |
| --- | --- | --- |
| `waiting_approval` | 对话中使用工具需要授权，`human_turns` 保存动作、工具结果和版本 | [`HumanReview.decide`](../../orbit/human.py#L299) 复核范围，批准后沿用原决策。拒绝则转 `stopped` |
| `waiting_reply` | 首轮向 `wait_for_reply` 指定的成员提问 | [`reply`](../../orbit/scheduler.py#L547) 校验发信人。委派后外部回信无效，须由[子任务回复父任务](../../orbit/scheduler.py#L586)。回信更新 `trigger_seq` 后重新入队 |
| `waiting_dependency` | 提交时指定 `dependency`，尚未执行 | [`dependency_ready`](../../orbit/scheduler.py#L478) 须匹配任务和依赖标识，重复通知无效 |
| `backoff` | 符合重试或冷却条件，记录 `retry_at` | 到期后由 [`due`](../../orbit/queue_policy.py#L58) 重新入队，仍受并发和成员状态限制 |

[依赖测试](../../tests/r05_policy.py#L81)和[回信测试](../../tests/r05_policy.py#L103)都并发发送两次相同通知，各自只有一次生效。[授权测试](../../tests/test_chat_approval.py#L191) 检查等待期间可以接新任务，停止后原申请失效。

## 离线和重启后还保留什么

成员离线时，[`defer`](../../orbit/continuations.py#L81) 放弃尚未领取的锁申请。原操作仍在内存中，[上线后重新申请锁](../../tests/test_member_recovery.py#L71)。如果用户[停止正在等锁的任务](../../tests/test_lock_integration.py#L181)，调度器还会丢弃原操作，迟到的通知无法让它继续。

进程重启后，生成器、锁申请和租约都已丢失。[`recover`](../../orbit/scheduler.py#L109) 只把符合恢复条件的等锁记录重新入队。在[崩溃测试](../../tests/test_r06.py#L103)中，R2 沿用原 `run_id`，根据消息上下文重新决策，从读文件开始。[待授权动作](../../tests/test_chat_approval.py#L203) 有持久化快照，重启后仍可在原会话审批。

## 死锁和超时的边界

文件锁只协调进程内的请求。同一 Run 追加锁申请时，[`_check_cycle`](../../orbit/locks.py#L191) 把持锁者和排在前面的冲突申请都算入等待关系。[形成环或读锁升级冲突](../../tests/r06_locks.py#L373) 时，锁管理器拒绝新申请，在锁历史中记录 `deadlock`，保留已有租约。需要从读改为写时，应先释放读锁，再申请写锁并复核版本。

[父任务等回信、子任务等父任务持有的锁](../../tests/r11_workflows.py#L262) 另有检查。子任务进入等锁状态 10 秒后，[`_check_delegates`](../../orbit/scheduler.py#L534) 在下次为子任务所属成员取任务时检查一次。若父任务持有的锁仍直接阻塞子任务，调度器只记录 `blocked` 事件，双方状态不变。持锁方需先释放锁，调度器不会强制解锁。

这 10 秒只用于诊断。普通文件工具默认没有等锁时限。若调用方显式设置 `timeout`，[锁申请超时](../../tests/r06_locks.py#L475) 也会触发通知，但领取时抛出 `TimeoutError`，不会授予租约。
