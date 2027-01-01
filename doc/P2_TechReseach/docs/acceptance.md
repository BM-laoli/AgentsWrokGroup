# 成果验收、版本关联与宿主校验

[返回索引](README.md)

**BIZ-002 改了两次文件，为什么签收的还是 v1？**

[`revision`](../orbit/engineering.py#L34) 根据文件内容计算，`version` 记录同一成果的送审次序。首轮修改后的版本 `b5c1dcaa6870` 测试失败，[宿主拦截了提交，验收历史仍为空](../tests/flash_business.py#L163)。自动返工和复测都在原计划里完成，复测通过、汇总完成后才第一次送审。

## 发出汇总前先核对事实

[修复前的 BIZ-002](../LiveVerification.md#L27) 中，文件和测试回执相符，Atlas 却称计时实现未改动。现在要判断返工后的正文来自谁，应查看群消息的 `summary_source`。验收记录中的 `author` 仍指负责汇总的 Atlas。

有自动返工记录时，[`repair_facts`](../orbit/planning/report.py#L38) 根据已采纳的失败记录和已完成的节点，列出首轮修改、失败用例、返工修改和复测结果。[`python_changes`](../orbit/planning/report.py#L23) 比较写入前后的快照，可补充识别出的函数名和简单增量变化。[`Collaboration.schedule`](../orbit/collaboration.py#L319) 把这些事实逐行交给 Atlas。

[`Scheduler._deliver`](../orbit/scheduler.py#L567) 在发给用户前调用 [`checked_summary`](../orbit/planning/report.py#L72)。草稿可以调整行序，行首可加短横线和空格，行尾可加句号。每行内容和出现次数都相符才保留草稿，标记为 `agent`。有增删、重复或改写时，[宿主直接用事实行生成正文](../tests/test_planner_report.py#L15)，标记为 `host`。没有返工事实行时会跳过这项比对。

[修复后的一次复验](../LiveVerification.md#L9) 中，Atlas 的草稿未通过逐行比对，群消息的 `summary_source` 为 **`host`**。宿主没有追加模型调用。群消息正文、任务图汇总、待审核版和已签收的 v1 一致。记录不足以判断草稿是格式不符还是事实有误。

## 提交和签收分别查什么

[`Acceptance.submit`](../orbit/acceptance.py#L226) 接收本群已完成的普通任务或整份 Planner 计划，不接受单个分支。提交成功后成果进入 `pending`。

对于计划，[`collect`](../orbit/results.py#L122) 按节点完成顺序核对文件。每次修改 Python 文件都会使此前的测试依据失效，最后一次修改后必须有同路径、同版本且退出码为 0 的[完整测试回执](../orbit/acceptance.py#L38)。[BIZ-002 的测试](../tests/flash_business.py#L209) 要求 `evidence` 中的 `revision` 和 `call_id` 都来自成功的复测。这次复测的版本是 [`412b132857c1`](../LiveVerification.md#L8)。

Markdown、TXT 的创建或编辑及 JSON 的编辑可用写入回执。[混合文件测试](../tests/test_file_delivery.py#L131) 确认文档回执不能替代 Python 测试。提交和签收都要[持读锁核对文件版本](../orbit/acceptance.py#L186)。选择 `approve` 签收时，宿主还会重新收集正文和证据，与待审核版逐项比较。[审核期间文件变化](../tests/test_planner_runtime.py#L136) 会阻止签收，成果仍为 `pending`。

## 退回后怎样提交 v2

[`Acceptance.decide`](../orbit/acceptance.py#L251) 只处理本群该成果最新的待审核版。选 `reject` 须写明修改意见。[返工流程测试](../tests/test_rework_flow.py#L39) 中，宿主退回初稿 `draft`，创建新计划 `edit` 时用 `rework_of` 绑定 v1 的记录 ID，提交成果时用 `replaces` 指向同一 ID。v2 的 `source` 是 `edit`，`work_id` 仍是 `draft`。用 [`history`](../orbit/acceptance.py#L209) 按 `work_id` 查询，就能一起看到已签收的 v2 和被退回的 v1。

[`_check_lineage`](../orbit/acceptance.py#L145) 逐版核对关联，要求每一版都属于原群和原工程，验收文件集合不变。[既有任务不能事后关联退回版本](../tests/test_lineage.py#L30)，按原绑定重复提交同一来源也不会增加版号。
