# Agent 配置与运行时

[返回索引](README.md)

**新增一名只读复核员，需要重启调度器吗？**

不用。宿主显式重载完整名单后，新成员就能在新会话接单。已绑定成员的群仍按原名单派单。要让新成员在这个群里工作，还要调用 [Collaboration.configure](../orbit/collaboration.py#L117)，传入包含新成员的完整群名单。

## 让 Nova 接到第一项任务

在 [agents.json](../agents.json) 的 `agents` 数组里追加一个对象。必填项只有唯一的 `id` 和非空的 `role`。例如把 `id` 设为 `Nova`，`role` 填“复核”，`tools` 只列 `read_file`。默认模式为 `Edit`，并发容量为 1。省略 `tools` 时，成员仍能收发消息，但默认没有工程工具。[load_registry](../orbit/registry.py#L67) 会检查重复 ID、未知字段和工具名。

启动时可用 [`webapp.py --agents`](../webapp.py#L330) 指定名单。运行中由宿主调用 [`scheduler.reload_agents(path)`](../orbit/reload.py#L23)。[重载测试](../tests/test_registry_reload.py#L24) 在 Iris 执行任务期间加入 Nova。Iris 的工作线程没有中断，Nova 在新会话中接单，原群向 Nova 派单则会被拒绝。

可以在线调整 `capacity`，缩容不会打断正在执行的任务。修改角色、提示或工具则要求成员空闲。[`_check_idle`](../orbit/reload.py#L9) 会检查活动任务、预期回信人和未结束的任务图。[下游成员测试](../tests/test_registry_reload.py#L115) 中，Nova 负责汇总，自己的任务尚未入队，调度器仍拒绝修改其定义。

热重载不能删除成员、更换已有 ID 或改变 `profile` 绑定。校验失败时保留原名单。

## 从读文件到交接

[RUN-001](../tests/local_r10.py#L21) 用预设动作模拟模型回复。Byte 先读文件，再编辑，随后发消息请 Pico 验收。Pico 回复收到。实际接入 Pi 时，每一步都由 Python 发起。

1. [PythonAgent.decide](../orbit/agent.py#L356) 准备历史消息、工具结果和本步可选动作，通过标准输入把请求交给 Node 子进程里的 [bridge.mjs](../01-pi-runtime/bridge.mjs#L13)。
2. Node 端的 [step](../01-pi-runtime/index.mjs#L147) 通过 Pi 调用一次模型，[decode](../01-pi-runtime/index.mjs#L55) 校验收件人、分工目标或工具参数，只返回一条消息、一次拆单或一个工具请求。
3. Python 在 [turn_steps](../demo.py#L42) 中复核动作和当前权限，再执行工具。读写回执进入 Byte 本轮的 `observations`。交接后 Pico 开始新的 Run，收到交接消息，工具结果列表为空。

名单可声明 `read_file`、`edit_file`、`write_file` 和 `run_tests`。[PythonAgent.tools](../orbit/agent.py#L395) 再按模式和实时权限筛选。`Chat` 禁用工具，`Plan` 最多允许读取，须声明 `read_file` 或开启 `plan_read`。Skill 只补充提示，计时工具 `measure` 要单独绑定到 `mcp`。本轮积累 5 条工具结果后，宿主不再提供工具。

[Node 测试](../tests/agent_runtime.test.mjs#L50) 检查解码时能否拒绝未授权的 `write_file`。[Python 测试](../tests/test_agent_runtime_config.py#L66) 跳过 Node，直接返回同类动作。宿主仍将任务标为失败，文件没有创建。

## 调用次数怎么算

普通任务的模型调用上限[默认为 18 次](../demo.py#L18)。[Scheduler.execute](../orbit/scheduler.py#L619) 在每次模型请求前扣一次，工具执行不另扣。RUN-001 只给了 4 次，Byte 用掉 3 次。交接会新建 Run，任务余额不重置，Pico 接手时只剩 1 次。

要让成员主动拆单，需用 `Edit` 模式，在 `dispatch_members` 中指定至少两位其他成员。首轮拆单获准后，[from_member](../orbit/collaboration.py#L155) 将余额分给各分支和汇总。

计划设有共享预算时，[debit](../orbit/run_limits.py#L49) 与任务扣减在同一事务内完成。[并发测试](../tests/local_r10.py#L70) 中两个分支争用最后一次额度，只有一个分支能发出请求。
