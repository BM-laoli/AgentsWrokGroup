# P2 · Pi 多 Agent 调度选型

建议保留 Python + SQLite 管理群内交接。先验证持久投递，再决定是否引入 Pi Coding Agent 扩展。模型决定交给谁，程序保证这次交接可追踪、可恢复。不要写死 Byte → Pico 的顺序。

## 复用边界

| 候选 | 可复用能力 | 接入条件和限制 |
| --- | --- | --- |
| [pi-messenger 0.15.2](https://github.com/nicobailon/pi-messenger) | 在线成员注册、点对点消息、文件预约、Crew 依赖任务并行 | index.ts 通过 Pi 的 sendMessage 触发会话，使用 steer。适合已有 Pi 会话之间的实时协作。收件箱消费后没有业务完成确认，文件预约也不能约束绕开插件的 Python 写入。 |
| [pi-subagents 0.91.0](https://github.com/nicobailon/pi-subagents/blob/main/docs/extension-api.md) | 前后台委派、并行、取消、恢复、进度事件、工具预算、结构化结果 | 子任务属于父会话，有 supervisor 通道和可选 intercom 桥。适合 Atlas 临时拉起多个评审。复用时由 Pi 宿主加载扩展，Orbit 映射运行 ID 与群任务。 |
| 当前 MiniDemo | 群成员身份、模型选址、Python 工具及 SQLite 历史 | 01-pi-runtime 只依赖 pi-agent-core 和 pi-ai 1.12.0。每次决策启动桥接进程，没有持续接收扩展事件的 Coding Agent 会话。 |

两个包都支持多 Agent 工作。直接使用完整扩展需要调整宿主，重新验证模型配置、工程目录、权限与工具注入。即便采用扩展，群消息和业务任务的关联仍由 Orbit 维护。每项工作只交给一个调度者，避免扩展和 Python 同时消费同一条 @。

## 本地故障实验

使用 npm 发布包和临时目录。未调用真实 LLM，未运行完整 Pi Coding Agent 宿主。

1. **MiniDemo 断线窗口**。用临时 Store，在 Bus.on_message 写入事件后抛 ConnectionError，模拟 webapp.py 的 publish 写回失败。原 Bus 和重新创建的 Bus 各执行一次 run。SQLite 留有一条 @Pico，Pico 共收到 0 次。原因见 [bus.py](orbit/bus.py) 的 send 先回调再入队，且 [demo.py](demo.py) 只把历史带回模型上下文。[webapp.py](webapp.py) 的全局 BUSY 还会让无关会话返回 409。
2. **Messenger 投递异常**。用 jiti 加载发布包 store.ts，向临时 inbox 调用 sendMessageToAgent，再调用两次 processAllPendingMessages。正常组和首次回调抛错组均为首次调用 1 次、再次调用 0 次、剩余文件 0 个。该版本在异常分支删除消息文件。这只证明同步回调异常时没有重投，不能推断每次离线都会丢信。
3. **Subagents 接口**。实际导入 bundle/delegation.js，运行时导出 request、started、update、response、cancel 五个事件常量。结合 src/api/delegation.d.ts 可知调用方要提供 requestId、ownerRunId、nodeId 等字段。单独导入此入口不会启动执行器。未验证后台进程崩溃恢复。

## 下一次只验证一次可靠交接

- 在同一 SQLite 事务中写群消息和每个目标的待办，唯一键为消息 ID 与接收人。用结构化目标字段，正文仅展示。关联群、任务、父消息和工程版本。用户可选择新任务或关联任务。
- HTTP 只提交和订阅。后台按 Agent 排队，短事务领取待办并记录租约与尝试编号。模型执行在事务外。提交结果时校验领取编号，完成旧待办与创建后续交接放在同一事务。进程重启扫描待办和过期租约。
- 区分投递与执行。允许重复投递，工具按操作 ID 记录回执。改文件前校验版本，崩溃后先核对目标内容，结果不明时暂停确认。Pico 的验收只对被测版本有效。
- 测试不通过由模型决定交给谁，基础设施超时才自动限次重试。等待用户只暂停关联任务。同版本同错误反复出现或预算耗尽时，群里说明原因并请用户介入。

验收时让 Byte 改桌宠，分别在交接提交后、Pico 领取后、Byte 写文件后强制中断。重启后无需用户补发 @，不重复改文件，不把旧版通过结果标到新版。另开一个群任务，确认前一个任务等待用户时仍能推进。
