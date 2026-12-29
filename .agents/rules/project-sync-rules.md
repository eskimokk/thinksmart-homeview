---
trigger: always_on
---

# ThinkSmart HomeView 文档与语音元数据强制同步规范

本项目采用 **单一事实源（Single Source of Truth）** 工程纪律：所有文档与语音交互元数据必须与代码和需求保持严格一致。

## 1. 默认完成条件（Definition of Done）
每当发生以下任意变更时，必须在同一轮任务中同步检查并更新对应文档，不得遗漏：

| 变更类型 | 必须同步更新的文件 |
| :--- | :--- |
| 新增、修改或删除产品功能需求 / UI 交互流程 | `REQUIREMENTS.md`、`backend/voice_capabilities.yaml`（及 `backend/app/services/voice_agent.py` 对应分支） |
| 架构调整、硬件/部署方案变化、新增/修改 API 或 WebSocket 事件、阶段里程碑推进 | `DESIGN.md`、`DEPLOY.md` |
| 目录结构变化、依赖增删、本地运行或真机部署命令变更 | `README.md` |
| 新增或调整前端可交互操作、开关、设置项或后端控制接口 | `backend/voice_capabilities.yaml`（含 `id`、`module`、`title`、`ui_sync`、`description`、`examples`、`parameters`、可选 `fast_path`）及 `voice_agent.py` 执行分支 |

## 2. 强制清理原则（做减法，不留垃圾）
* **禁止只做加法**：当某个需求、方案、组件或配置被废弃或替代时，必须**坚决删除旧描述与旧示例**，不得在文档中保留过时内容或堆叠历史草稿。
* **禁止散落硬编码**：语音能力 schema 与本地高频短路正则统一维护在 `backend/voice_capabilities.yaml`，不得在其他代码中重复定义。

## 3. 边界说明
* 纯 Bug 修复或不影响功能描述、交互规范、接口与目录结构的细微样式微调，无需强行修改文档；但应在任务完成时确认是否触发了上述同步表。

* 修改采音、预连、停录、打断或播报时，以 [语音交接约束与回归入口](../../DESIGN.md#342-语音交接约束与回归入口) 对照所有权和 PCM 边界。同步修改受影响的契约与回归测试；实机参数调整须记录对照样本、设置与测量结果。
