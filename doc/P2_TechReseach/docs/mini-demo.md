# ResearchMiniDemo 设计

[文档首页](README.md) · [调度总览](scheduler/README.md) · [验证记录](verification.md)

**ResearchMiniDemo 是 P2 原工程里的实验场景、运行入口和验证方法。** Web 服务、本地调度测试和真实模型业务验证共同使用 `orbit` 下的 Scheduler、任务图、存储和受控文件工具。已经验证的机制可以在这套工程中直接使用，无须另做一次从 MiniDemo 到 P2 的调度器移植。

## 为什么选番茄钟

“把延长时间改到符合项目约定，验证不同计时状态”足够小，可以在一次测试中核对每步，又能把六个系统连起来。验收有可观察的标准，运行中剩余时间和截止时间都应增加，暂停时只增加剩余时间，待机不变，菜单必须绑定到延长功能。

[示例成员配置](../agents.json)里，Atlas 负责统筹，Byte 负责读取和编辑，Pico 负责测试。[真实业务测试](../tests/flash_business.py)按场景调整临时名单和审批规则。BIZ-001 还在运行中加入分析成员 Iris。测试在临时副本执行，[pet_suite.py](../orbit/pet_suite.py) 从受锁保护的文件快照中提取计时方法，实测三种状态并检查菜单绑定。桌宠界面、操作系统休眠和真实鼠标点击不在此套件覆盖范围。

## 从入口看分层

```mermaid
flowchart TD
    UI["本地 Web 客户端"] --> W["webapp.py"]
    H["Python 研究宿主与测试"] --> P["Planner / Collaboration"]
    H --> S["Scheduler"]
    W --> S
    W --> P
    P <-->|"就绪节点与完成回执"| S
    S <-->|"领取、状态、事件"| DB[("SQLite")]
    S --> C["权限、记忆与本轮上下文"]
    C --> R["PythonAgent 与执行循环"]
    R <-->|"单步决策"| N["Node.js / Pi / 模型"]
    R <-->|"受控文件与快照测试"| T["本机工程工具"]
    R -->|"动作和回执"| S
    DB --> V["按会话读取进度"]
    S --> A["提交成果、核验版本与签收"]
```

- **谁决定下一步可不可以做**　[调度器](scheduler/README.md)检查容量、身份和依赖。[权限系统](permissions.md)决定是否允许工具操作。[Planner](planner.md)把受支持的目标拆为步骤，并根据实际测试回执决定是否返工。
- **谁提出具体动作**　[Agent Runtime](runtime.md)把[上下文与记忆](memory.md)和工具范围交给模型。模型返回本轮动作或消息，Python 宿主校验后调用工具。Node.js 承担一次模型决策的桥接工作，跨群排队和恢复由 Python 与 SQLite 管理。
- **谁认定已交付**　[成果与验收](acceptance.md)核对成果来源、版本和测试回执。分支回复、一次测试通过、用户签收各有独立记录。

## 三种运行方式会接触什么

| 方式 | 使用的数据 | 适合回答的问题 |
| --- | --- | --- |
| [本地批次](../tests/batches.py) | 临时工程和数据库，按需提供本地决策输入，默认拦截 Pi 桥接 | 等锁能否让槽、旧回执是否被拒、重启是否重复写入 |
| [真实 Flash 场景](../tests/flash_business.py) | 临时工程和会话库，只读使用已保存的模型配置。调用真实模型，审批和签收由测试宿主执行 | 模型能否按实际工具反馈协作，失败信息是否到达返工成员，最终记录能否核对 |
| [Web 研究模式](../webapp.py) | `--research` 使用 `.data/research` 中独立的持久库和工程副本。首次缺少目标文件时才从示例工程创建 | 同群派单、断线续读、取消和进度展示。发起模型任务会产生实际请求 |

Web 的单派和固定分工可以观察调度行为。Planner 预览、计划审批、成果签收等完整业务实验通过 Python 宿主接口进行。实验结论按入口区分，不能由后端测试推断所有页面都已实现。

## 在本地看一次计划生成

在 P2 根目录使用项目 Python 环境执行下面的代码。它只创建临时文件、加载成员并预览计划，不启动执行线程，也不读取模型密钥或调用 API。

```python
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from orbit.engineering import FILE
from orbit.registry import load_registry
from orbit.scheduler import Scheduler
from orbit.store import Store
from tests.live import SOURCE

with TemporaryDirectory() as tmp:
    root = Path(tmp).resolve()
    (root / FILE).write_text(SOURCE, encoding="utf8")
    with closing(Scheduler(Store(root / "preview.sqlite3"), registry=load_registry())) as q:
        draft = q.planner.preview(
            "team", "修复计时误差并运行测试",
            leader="Atlas", root=root, filename=FILE,
        )
        for n in draft["nodes"]:
            print(n["node_id"], n["agent_id"], n["depends_on"])
        assert q.active() is None
```

用当前默认名单，预期先看到 `s1 Byte []`，再看到 `s2 Pico ['s1']` 和 `summary Atlas ['s2']`。这里可以确认选人和依赖。真正提交时宿主会根据当时的负载和权限重新生成计划。

## 两条验证路径

想逐步跟踪各成员何时执行、等待和恢复，可先读[番茄钟工单全流程](scheduler/walkthrough.md)。

**正常交付**　BIZ-001 把正确的延长时长只写进项目记忆，把工单号写入群记忆。Iris 在 Byte 等待写入授权时先完成独立分析。Byte 按约定修复后，Pico 等两个前置步骤完成再执行测试，Atlas 汇总，宿主签收。

**失败返工**　BIZ-002 首轮只允许修菜单。完整回归暴露时长问题，宿主拒绝提交失败版本，挂起原测试节点并派回 Byte。返工获得独立授权后，原测试节点重新执行。最终核对聊天正文、任务图结果、测试版本和签收内容。详见[返工流程图](scheduler/collaboration.md)及[修复后的实测记录](../LiveVerification.md)。

两条场景均使用单槽限制成本。多槽并发、极端竞争和故障注入的证据来自[调度批次](verification.md)。
