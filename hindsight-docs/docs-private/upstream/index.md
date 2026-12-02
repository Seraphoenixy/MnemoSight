# 上游同步状态与流程

## 当前对应关系

| 项目 | 记录 |
| --- | --- |
| private 初始快照 | `ea5330491a69802747adb503b31e81906f381dd4` |
| 对应上游基准 | `55dde528`；其完整文件树与初始快照相同 |
| 最近评估边界 | `a4299d0d7db09393484aa72cdb1bf0b4a8d5daa7` |
| 同步方式 | 筛选上游提交，按顺序移植保留目录的补丁 |
| 最近批次 | [2026-12-02 生成协议收敛](2026-12-02-llm-protocols.md) |
| 暂缓功能 | 无 |

旧 `private` 从独立快照开始，现有 MnemoSight `main` 延续独立维护。当前分支与上游无共同祖先。文件树一致确认了初始内容来源，但不会让 Git 自动建立祖先关系。上游提交范围以连续两次评估 SHA 为准。

最近批次只移植了指定提交中的保留目录；已裁剪的系统测试、评测和文档站点资源没有恢复。未引入内容必须继续保留在暂缓或跳过清单中。

HTTP MCP 已按用户要求纳入保留范围（默认关闭），不再因独立 stdio MCP 已存在而跳过。

## 分支与远程约定

- `origin/main` 跟踪 MnemoSight 的独立维护分支。
- 上游地址为 `https://github.com/vectorize-io/hindsight.git`，显式获取其 `main` 至 `upstream/main`。
- 远程跟踪引用会移动，完整 SHA 固定不变；每轮记录评估前后的 SHA，不能只记分支名或日期。

## 下一轮同步步骤

1. 检查工作区、暂存区和现有同步记录，确认尚未提交的改动。
2. 从 Hindsight 仓库获取上游 `main`。Git 传输受限时，用 GitHub Compare 和各提交的补丁固定评估范围。
3. 从当前评估边界到最新引用列出新增提交，同时重新检查此前暂缓的功能。
4. 按[裁剪边界](../maintenance/trimming.md)筛选，逐项决定引入、部分移植、暂缓或跳过，并写明原因。
5. 按上游顺序移植；保留本地配置默认值、原生推理与 Magpie 生命周期，检查同一文件的前置依赖。
6. 运行受影响部分的测试和必要 lint；只在用户要求时执行全量测试。
7. 创建新的日期批次记录，更新本页的评估边界和暂缓项；核对代码与记录一起进入提交。

获取与比较示例：

```bash
git status --short
git fetch --no-tags https://github.com/vectorize-io/hindsight.git refs/heads/main:refs/remotes/upstream/main
git log --reverse --oneline a4299d0d7db09393484aa72cdb1bf0b4a8d5daa7..upstream/main
git show <待评估提交>
```

## 批次记录要求

每个批次独立存为 `YYYY-MM-DD.md`；同日多轮增加主题后缀。记录上游基准、评估终点、每个提交的完整 SHA、处理方式与原因、路径过滤、本地适配和实际验证结果。

历史批次保留当时结果；下一轮只更新本页入口与新批次，不覆盖旧清单。提交、推送状态以 Git 实际状态为准，文档不充当暂存区状态标记。
