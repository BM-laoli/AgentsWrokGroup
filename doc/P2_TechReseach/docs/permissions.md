# 计划审批、工具授权与拒绝后的恢复

[返回索引](README.md)

**计划已经批准，Byte 为什么还在等？**

批准计划只确认分工和补充要求。Byte 的写权限设为 `ask` 时，宿主还要单独批准修改。先用 [`human.pending(thread)`](../orbit/human.py#L168) 查本群待办，按 `kind` 区分 `plan` 和 `tool`。只有宿主调用 [`human.decide`](../orbit/human.py#L299) 才能作决定，群里回复“同意”不会放行。

## 工具能否申请

[`Permissions.decision`](../orbit/agent.py#L234) 先检查模式，再检查工具需要的能力。`Chat` 禁用工具，`Plan` 最多允许读文件。`Edit` 下，所需能力全部为 `allow` 才能直接使用工具。只要有一项为 `deny` 就拒绝，其余情况需申请。关闭 `can_request` 会把 `ask` 也按拒绝处理。

[`PythonAgent.tools`](../orbit/agent.py#L395) 还会核对[成员声明的工具](../tests/test_access_policy.py#L42)，批准无法增加未声明的工具。即使写入已经排队，[执行前撤销写权限](../tests/test_human_review.py#L132) 仍能阻止修改。

## 从批准分工到允许写入

1. 只要有入选成员处于 `Plan` 模式，[`plan_gate`](../orbit/human.py#L139) 就会暂停整份计划。[BIZ-001 的配置](../tests/flash_business.py#L35) 把负责汇总的 Atlas 设为 `Plan`。宿主可用 [`revise`](../orbit/human.py#L224) 追加要求。分工不变，旧申请编号失效，批准新申请后补充要求才会写进各步的任务提示。
2. 计划获批后，[`tool_gate`](../orbit/human.py#L150) 在节点入队前检查工具授权。[BIZ-001](../tests/flash_business.py#L68) 中，Byte 等待 `edit_file` 授权时，Iris 已完成独立分析，文件仍是原版。测试宿主批准后 Byte 才能修改。Pico 要等两个分支都完成才开始测试。
3. 宿主[复核群成员、节点修订号和操作范围](../orbit/human.py#L236) 后，才会接受工具审批决定 `approve`。授权仅限当前节点的本次任务。[BIZ-002](../tests/flash_business.py#L141) 中，Byte 首轮和返工都修改同一文件，测试宿主仍须分别批准 `s1` 和 `repair-s2-1` 的写入。

若为工具选择 `task`，同一计划内的同一成员可在操作、路径和待批工具完全相同时复用授权。申请运行测试还要核对套件。[多文件测试](../tests/test_human_review.py#L145) 里，同一路径的返工能复用授权，另一个文件仍须单独申请。

## 拒绝后从哪里继续

对整份计划选 `reject` 会取消任务图，不能用 `retry` 重启。拒绝计划内的工具则只拦住对应步骤。宿主可用 [`human.retry(thread, old_id)`](../orbit/human.py#L323) 让调度器重新检查。若仍需审批，再查待办，用新编号批准。[拒绝写入测试](../tests/test_human_review.py#L89) 确认旧编号不能再用。

普通会话在选定工具后才申请。[`ChatTurn`](../orbit/human.py#L90) 保存原动作和本轮观察结果，Run 进入 `waiting_approval` 并释放执行槽。拒绝后 Run 停止，独立会话仍保留快照，可在[重启后重新申请](../tests/test_chat_approval.py#L72)。宿主复查当前权限和操作范围，获批后从原动作继续，原决策不重复扣预算。

[主动停止任务](../tests/test_chat_approval.py#L102) 会清除恢复所需的快照。[并行分支](../tests/test_chat_approval.py#L138) 和[委派子任务](../tests/test_chat_approval.py#L174) 被拒后不能脱离原任务单独恢复。
