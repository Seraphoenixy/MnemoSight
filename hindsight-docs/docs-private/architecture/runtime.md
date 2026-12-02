# 当前运行架构

## 组件职责

| 组件 | 职责 | 主要实现 |
| --- | --- | --- |
| coding-agents | 编码代理记忆采集、检索与 stdio MCP 工具 | `hindsight-integrations/coding-agents/src/` |
| Magpie 插件 | 状态显示、启动、停止、重启、打开管理界面 | `src/magpie.ts`、`src/core/magpie-process.ts`、`hindsight-integrations/magpie/page/` |
| 控制平面 | 记忆库、知识库、Dream、Working Rules 与服务端设置 | hindsight-control-plane/ |
| API | retain、recall、reflect、知识库、后台任务与静态管理界面 | hindsight-api-slim/ |

## 管理界面与本地进程

控制平面由 Vite 构建，FastAPI 在同一端口的 /ui/ 下提供静态页面。
浏览器使用同源 API 请求。服务端设置由 FastAPI 处理。
Magpie 通过 Coding Agents 管理本地 API 进程，并在系统浏览器打开控制平面。
编码代理会话启动不自动打开管理界面。DSH 保留原生记忆集成。

## 默认配置与依赖

| 项目 | 当前值或行为 |
| --- | --- |
| 全局 LLM 并发 | `2` |
| retain / consolidation LLM 并发 | 分别为 `1` / `1` |
| HTTP MCP | 保留功能，默认关闭；支持多库、单记忆库和单知识库端点，coding-agents 的 stdio MCP 同时保留 |
| 记忆嵌入 | `local`（模型 `qwen3-0.6b`），由原生 llama.cpp 服务提供；不是原先的 Python 模型栈 |
| 记忆重排 | `rrf` |
| Dream | 默认每日检查一次，为最近 24 小时未运行且没有进行中任务的记忆库提交异步整理；控制平面也可手动触发 |
| 决策模型 | 默认关闭。启用后，召回、整合初筛、Reflect 和页面刷新共享决策客户端实现 |
| 知识库 | 默认关闭；嵌入默认 `text` |
| 知识库文本分段 | `512` tokens，随 2026-11-23 上游移植调整 |
| 云端依赖 | `boto3`、`litellm`、`obstore` 为可选 cloud extra |

配置的事实来源为 `hindsight-api-slim/hindsight_api/config.py`；Provider 行为以 `engine/embeddings.py`、`engine/cross_encoder.py` 和 `engine/providers/` 为准。Profile 环境变量可覆盖默认值。

心智模型默认 delta：直接分页读取上次水位之后的事实，按批生成结构化编辑，跳过多轮 reflect 与候选正文生成。自动刷新默认合并间隔为 300 秒，显式刷新立即执行；首次生成与 full 模式仍运行 reflect。见 [ADR-014](decisions/014-direct-delta-refresh.md)。

本地设置可选 Antigravity 作为 API 的 LLM 后端。服务进程通过同一系统用户已登录的 `agy` 执行模型调用。Antigravity 编码代理的记忆 hook 仍走 Coding Agents 集成。

HTTP MCP 通过 `HINDSIGHT_API_MCP_ENABLED=true` 启用；知识库工具还需 `HINDSIGHT_API_ENABLE_KB=true`。每库 `mcp_server_instructions` 配置连接初始化说明（最多 4000 字符），知识库搜索可通过 `enable_reranking` 覆盖服务端默认值。

## 工程知识与经验

Coding Agents 默认使用按项目隔离的共享库。项目身份取自主仓库目录名（Unicode NFC、转小写，
标签和文档 ID 使用 URI 编码），不含本地路径短校验。同名工作区跨机器共用项目身份；用户负责
为不等价的工作区命名不同名称。Linked worktree 仍取主仓库名。项目页面文件夹只显示归一化名称。
既有带路径短码的标签、文档 ID 和页面目录不会自动重写，其内容仍可通过跨项目查询或管理界面访问。
对话写入通过 `conversation` 策略由服务端提取有来源的工程结论，允许普通任务产出零条。
项目决策、约束和具体修复归为世界事实。同一次排障中，已验证且能指导后续诊断、验证或改用替代方案的方法
可以另存为经历，记录适用条件、方法和验证依据。同一结论只保留一次。
`hindsight_ingest_document` 从显式提交的文档提取有依据的知识。默认关闭后台代码巡检、
Git 历史导入和历史会话导入。

共享模式下，宿主 Stop Hook 通过现有异步 retain API 提交已完成的对话片段并立即返回。服务端把
提取和写入登记为后台 retain 操作，供 worker 执行。模型较慢时不再占用 Hook 的 30 秒时限；
操作可在活动列表查看状态，失败后可从操作记录重试。相同会话片段使用幂等操作 ID，
重送不会登记第二个任务。

Coding Agents 的自动注入只走检索路径：`autoInject` 默认 `recall`（可选 `pages`、`none`），
在首个提示注入一次，不调用子 LLM。`hindsight_reflect` 仍是显式工具，调用时使用服务端子 LLM，
不参与自动召回；页面刷新、consolidation 与 retain 提取属于后台记忆维护。
服务端默认关闭重排（`enable_reranking: false`），召回直接使用 RRF 融合顺序，
跳过 cross-encoder 和 recall decision model。显式启用重排后才使用对应服务端模型配置。

事实时间区分 `mentioned_at`（来源提及时间）与 `occurred_start/end`（事件发生范围），
召回工具与自动注入均透传。会话写回保留各轮来源时间，提取按来源支持的精度记录已确认决策、
变更和验证事件；未知时间保留为空，不以入库时间补齐。明确的旧值、新值、适用范围与替代时间
保存在结论中；发生时间不等于规则有效期，也不凭较新的记录时间自动归档旧事实。

实体列表、详情、关系图和实体时间线统一从当前可见记忆统计：包含直接关联的事实，以及通过
来源事实继承实体的 Observation。没有可见关联的注册实体不计入页面总数。

工程共享库默认启用按结论合并 Observation。后台合并在当前项目范围内比较已有结论，
把支持同一决策、约束或排障经验的事实合成一条，后续同主题补充更新原条目。
常规实现过程可以跳过，适用版本或条件不同的规则分别保留。配置项
`consolidation_group_by_conclusion` 支持库级设置和 scope 策略覆盖。现存 Observation
如需重新生成，可以从保留的原始事实执行 Observation 重建。

宿主 Agent 通过 `hindsight_recall` 与 `hindsight_edit_memory` 管理已有记忆：前者直接召回世界/经历事实，后者在用户明确要求后用召回时的原文与状态校验版本，并执行重写、归档或恢复。

## Dream 整理与托管技能

Dream 在 `hindsight-api-slim/hindsight_api/engine/dream/` 中扫描当前记忆库，以 LLM 对候选进行判定，并把结果保存为待审核提案。默认覆盖库内各项目；手动触发接口 `POST /v1/default/banks/{bank_id}/dream` 可传入 `project_id` 限定来源范围。后台维护每小时检查过去 24 小时的全库运行记录。默认四阶段为 `compact`、`prune`、`promote_rules` 和 `promote_skills`。请求中的 `modes` 选择阶段，`max_llm_calls` 限制模型调用次数。

- `compact` 从新增和更新的记忆出发，在同一记忆作用域和事实类型内评估重复或替代。它从状态键、Observation 来源、记忆链接和向量近邻选取有界候选，随后加载候选正文。判定缓存使用候选及证据版本、模型和策略版本。扫描按阶段记录进度，并定期回查旧记录。
- `prune` 独立扫描较早且未被召回的低显著性记忆，生成待审核清理提案。
- `promote_rules` 提取有原文依据、适用于多个工作区的行为准则，采纳后写入全局规则池。
- `promote_skills` 从独立完成的案例生成或细化托管 `SKILL.md`，并保存关键步骤的证据引用。全局 Skill 要求不同来源项目验证同一核心流程。共享标签用于检索，案例的来源项目用于晋升判定。

提案保存在 `dream_proposals`，默认有效期为 14 天。拒绝后的默认冷却期为 30 天。应用时检查提案有效期、来源是否仍与审核快照一致，以及操作的作用域。合并 Observation 时迁移来源关系、更新证明数并记录合并历史。旧状态被替代后移入失效归档。控制平面支持按操作筛选和分页，并在任务到达终态后刷新提案。`auto_apply_high_confidence` 只允许文本、上下文和标签一致的高置信度重复合并自动应用。`dry_run` 记录运行结果而不写入提案。

Coding Agents 在 SessionStart 查询全局和当前项目的已批准 Skill，并同步到对应的宿主技能目录。客户端使用文件归属和上次同步摘要识别可更新的文件。同名本地文件或修改过的托管文件保留原内容，冲突记录到客户端诊断日志。采纳全局 Skill 时保留来源记忆。缺少项目归属的历史项目 Skill 可以在控制平面查看，项目归属列由迁移 `q2b3c4d5e6f7` 添加。

## 工作准则（Working Rules）

Working Rules 为租户级全局行为准则，对应数据表 `working_rules` 与服务接口 `/v1/default/working-rules`。按库隔离的 `directives` 用于服务端 `reflect`。

- 容量与固定预算由 `HINDSIGHT_API_WORKING_RULES_LIMIT_BYTES`（默认 `14336`）、`HINDSIGHT_API_WORKING_RULES_PINNED_LIMIT_CHARS`（默认 `3072`）与 `HINDSIGHT_API_WORKING_RULES_ENTRY_MAX_BYTES`（默认 `8192`）控制。超出总量时仅归档非固定条目（`is_archived = TRUE`，`archive_reason = 'capacity_overflow'`），不会自动转存为记忆库事实。
- 同一租户的规则写入在事务中串行执行，容量和正文去重基于锁内的规则状态。PostgreSQL 迁移 `f42c9a8e613b` 会移除限制规则正文长度的旧索引。
- PostgreSQL 整库备份包含工作准则。恢复旧备份时保留目标库已有规则。
- 服务端数据库与 Control Plane 全局页 `/[locale]/working-rules` 为唯一管理入口；不维护本地 Markdown 双写文件，仅通过 `/v1/default/working-rules/export` 按需导出 Markdown。已归档条目可在 Control Plane 中恢复（Restore）或显式转存到指定记忆库（Promote）。
- Control Plane 提供“AI 整理”页签，调用 `/organize/preview` 与 `/organize/apply`。应用时在同一事务中校验 `expected_revision` 并执行选中的提案。
- Coding Agents 在 `SessionStart` 注入全局活跃规则。后续提示钩子在投影 `revision` 变更时更新规则块，并清除已变为空的规则集。MCP/DSH 暴露 `hindsight_working_rules` 与 `hindsight_manage_working_rules`。

详见 [ADR-008：工作准则独立子系统](decisions/008-working-rules.md)。
