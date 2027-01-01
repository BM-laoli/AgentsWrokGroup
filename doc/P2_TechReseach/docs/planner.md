# Planner 的拆解、改派与自动返工

[返回索引](README.md)

**负责人离线和测试失败，调度器分别怎么改任务图？**

负责人离线时，调度器可以给尚未执行的步骤换人，群事件 `reassign` 记录原负责人和接手人。测试失败且符合返工条件时，调度器保留原测试节点，新增修复步骤。查 `replan` 事件就能找到失败版本和修复节点编号。

## 从目标生成任务图

[`Planner.preview`](../orbit/planning/planner.py#L65) 只读当前状态，不派单、不调用模型。首次 [`submit`](../orbit/planning/planner.py#L73) 会按当时的成员和负载重新选人。用同一编号重提相同请求会拿到原回执。要查改派后的分工，用 [`collaboration.describe`](../orbit/collaboration.py#L257) 看图中各节点的 `agent_id`。

[`_decompose`](../orbit/planning/decompose.py#L63) 识别分析、读取、修改和测试。“同时”让步骤共享前置条件，“然后”让下一阶段等前一阶段全部完成。遇到否定、举例等表述或[无法识别的分句](../tests/test_planner_decompose.py#L56)，Planner 只分析整条目标，不使用工具。指定 `filenames` 后，工具步骤按文件展开，[`link_files`](../orbit/planning/dependencies.py#L15) 再补上文件依赖。

[`choose_member`](../orbit/planning/select.py#L38) 先在群内筛选统筹人可委派的在线成员，检查每个人是否能按顺序使用所需工具。比如，编辑要求同一人先读再改。候选人按角色匹配、技能匹配、负载和成员 ID 依次排序。[`build_plan`](../orbit/planning/build.py#L27) 让统筹人的 `summary` 等待所有末端步骤。

## 哪些步骤能改派

步骤刚就绪时，若负责人已离线，[`Collaboration.schedule`](../orbit/collaboration.py#L261) 会在工具审批前调用 [`available`](../orbit/planning/reassign.py#L62) 寻找接手人。[`set_online`](../orbit/scheduler.py#L225) 更新在线状态时，[`rebalance`](../orbit/planning/reassign.py#L71) 按排队顺序检查离线成员的任务。[改派测试](../tests/test_planner_reassign.py#L42) 中，调度器停止 DevA 的旧任务，给 DevB 重新派单。旧任务的迟到结果不能完成该节点，共享预算保持不变。

找不到合适人选就保留原分工。任务一旦被领取或带有写入标记，就不能改派。工具申请或授权会固定对应步骤的负责人，[计划审批会固定整份名单](../tests/test_planner_reassign.py#L151)，批准后仍然有效。汇总和动态新增的返工节点也不参与改派。

## BIZ-002 如何回到原测试节点

1. [Byte 在 `s1` 修复菜单绑定](../tests/flash_business.py#L129)，Pico 在 `s2` 测试，首轮 4 项只通过 2 项。[`execution.complete`](../orbit/planning/execution.py#L99) 从 `s2` 的实际输入追溯同一文件最近的上游修改，确认本轮 `run_tests` 的失败回执对应这次修改后的版本。
2. [`adjust`](../orbit/planning/adjust.py#L6) 调用 [`dag.wait_for`](../orbit/dag.py#L395) 挂起这次测试，新增 `repair-s2-1` 并交给原编辑者 Byte。[`failure_details`](../orbit/planning/diagnostics.py#L11) 最多提取 4 个失败用例，不转发堆栈。[复验记录](../LiveVerification.md#L7) 显示，Byte 收到了 `test_paused` 和 `test_running` 的实际值与期望值。
3. Byte 重读失败版本，把延长时长从 60 秒改为 300 秒。调度器将返工结果交回 `s2`，由 Pico 复测。4 项全部通过后，Atlas 才收到汇总任务。[节点历史](../tests/flash_business.py#L205) 显示，`s2` 的两次尝试分别为 `suspended` 和 `done`，汇总节点只执行了一次。

每个测试步骤默认可返工 1 轮，`max_repairs` 可设为 0 到 2。返工前，共享预算至少要剩 6 次决策，供修改、复测和汇总使用。若目标[只要求运行测试](../tests/test_planner_runtime.py#L145)，失败也不会触发修改。若[返工前文件已变](../tests/test_planner_runtime.py#L189)，宿主会拦住针对旧版本的写入。
