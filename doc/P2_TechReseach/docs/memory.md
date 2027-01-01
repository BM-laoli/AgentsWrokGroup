# 群记忆与项目记忆

[返回索引](README.md)

**Byte 等待回信时，宿主更新了群约定，再把问题委派给 Pico。两人各读到哪一版？**

[委派测试](../tests/test_memory_runtime.py#L70) 里，Pico 接到新任务，读到更新后的约定。Byte 收到 Pico 的新回信，恢复时仍用原约定。调度器在每个 Run 入队时保存选中的记忆，执行时再根据触发消息组织对话历史。

## 哪些约定可以跨群使用

宿主在调度器事务中调用 [memory.put](../orbit/memory.py#L29) 写入约定。省略 `thread` 时，同一数据库里指向同一工程根目录的群共享项目记忆。传入 `thread` 时，群记忆只对该工程下的指定群生效。工程路径先规范化，群 ID 必须[精确匹配](../tests/test_group_memory.py#L15)。

同一范围内重写同一个键会替换正文并生成新版本。正文最多 1500 个字符。聊天和工具输出不会自动存入记忆。成员的 `read_group_memory` 和 `read_project_memory` 默认都开启，可以分别关闭。关闭群记忆不会隐藏已经发到群里的公开消息。

## 入队时选取记忆

[Scheduler._enqueue](../orbit/scheduler.py#L271) 在创建 Run 的同一事务中调用 [capture](../orbit/project_memory.py#L16)。每个允许读取的范围各取最近 64 条候选，用触发消息的正文匹配记忆。

[select_memory](../orbit/context.py#L41) 将文本拆成词和相邻的汉字对。键名每命中一项计 2 分，正文计 1 分，同分时较新的版本优先。两边都有匹配且空间足够时，优先各取一条。记忆按整条选取，序列化为紧凑 JSON 后最多 3000 个字符，随 Run 存入 `run_memory`。

交接、委派和新分支按接收成员重新选取。同一个 Run 重试或在重启后恢复时，[scoped_member](../orbit/collaboration.py#L41) 读取原快照，再按当前权限过滤。修改或删除约定不会改写快照。若关闭了某个范围的读取权限，恢复时就不再通过 `memory` 发送该范围的条目。[恢复测试](../tests/test_project_memory.py#L85) 还核对了空快照和旧库中已有的 Run，两者都不会补入新记忆。

## 执行时压缩历史

[tasks.context](../orbit/tasks.py#L96) 取出最多 30 条可见消息。以分工指令 `assignment` 开始的任务不混入其他任务的群聊记录。[select_history](../orbit/context.py#L77) 优先保留触发消息和当前任务消息，再补入去重后的公开对话，最后按时间排序。

[turn_steps](../demo.py#L42) 为记忆、消息发送人和正文设置了合计 14000 个字符的预算。系统提示和本轮工具结果另计。旧消息过长就保留首尾，连同省略标记最多 1024 个字符。触发消息是例外。剩余空间放不下时，本轮先舍弃记忆。即使这条消息本身就超过预算，也会保留原文。[压缩测试](../tests/test_memory_runtime.py#L89) 核对了压缩后的请求和原始事件，确认数据库中的消息仍然完整。

## BIZ-001 中谁能看到工单号

[prepare_plan](../tests/flash_business.py#L23) 把“每次延长 5 分钟”写进项目记忆，把临时生成的工单号写进群记忆。[test_biz_001_timer_repair](../tests/flash_business.py#L68) 逐次检查发给模型的请求。Byte 等待写入授权时，Iris 先做分析，请求里没有记忆。随后 Byte 修改、Pico 复测，两人的请求都只带项目记忆。Atlas 汇总时能读到群里的工单号。

据[复验记录](../LiveVerification.md#L29)，Byte 把临时样本的延长时长从 60 秒改为 300 秒，Atlas 在汇总中引用了 `TP-96B0BA`。这次复验覆盖了正常交付流程，重启后能否沿用原约定由[离线重放测试](../tests/test_memory_runtime.py#L20) 单独检查。
