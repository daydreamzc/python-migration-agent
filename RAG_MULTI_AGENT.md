# 迁移 Agent 的 RAG 与多 Agent 协作

本轮扩展位于 Python 依赖迁移项目。原有单 Agent、双版本测试和独立验收继续可用。

## 整体流程

```mermaid
flowchart TD
    A[源码与迁移目标] --> B[双版本复现]
    B --> C[按依赖及版本过滤知识]
    C --> D[BM25 关键词召回]
    C --> E[多语言 E5 向量召回]
    D --> F[RRF 排名融合与文档去重]
    E --> F
    F --> G[修复 Agent 的 LangGraph 工具循环]
    G --> H[双版本可见测试]
    H -->|失败且有预算| G
    H -->|通过| I[独立审查 Agent]
    I -->|引用有效的具体问题| G
    I -->|审查通过| J[干净副本独立验收]
    J --> K[补丁、测试结果、检索与协作记录]
```

单 Agent 模式跳过独立审查节点。模型仍可在修复工具循环中搜索、读取、编辑和测试。审查 Agent 使用独立提示和会话，可自行选择搜索、读取以及批准或退回；仅修复 Agent 有编辑权限。

启用知识库时，修复角色还可通过 `retrieve` 动作主动提出补充检索问题，查询仍受本次依赖与版本约束。该调用经过真实 MCP，并把召回结果与排名交回修复循环。

## RAG 实现

- 文档来自项目维护的迁移知识摘要，包含原文 URL、依赖和源/目标版本；摘要不是完整官方文档镜像。
- 长正文按 520 字符切块，相邻块重叠 80 字符，保留块 ID 和原文偏移。
- BM25 使用 SQLite FTS5，并补充中文二元切分。API 名、异常名等精确词仍可直接匹配。
- 稠密向量由 `intfloat/multilingual-e5-small` 生成，384 维，在 CPU 上运行。query/passage 前缀和带 attention mask 的平均池化遵循模型说明。
- 向量在 SQLite 中持久化，按模型标识及正文指纹缓存。更新文档时作废对应旧向量，变更模型时使用独立缓存。
- 先按依赖及两个版本过滤，再分别召回最多 20 个候选。混合模式用 `1/(60+rank)` 的 RRF 融合排名，按文档 ID 去重后返回最多 3 条。
- 每条结果保留 URL、块 ID、两路排名、余弦分数和融合分数，随 MCP 返回并写入任务报告。
- 当前知识量较小，向量搜索为精确余弦遍历，未部署近似检索集群。数据库规模扩大后可以替换为向量数据库。
- 向量模式在模型不可用或索引过期时明确失败；混合模式可退回 BM25，报告 `degraded=true` 及原因。不会用随机或哈希向量冒充语义 embedding。

## 多 Agent 协作

| 角色 | 可用动作 | 职责 |
|---|---|---|
| 修复 Agent | search、read、edit、test | 定位源码、修补、根据测试与审查反馈调整 |
| 审查 Agent | search、read、approve、request_changes | 从独立上下文检查兼容性和遗漏，不能修改源码 |
| 独立验收程序 | 双版本测试、干净副本复验、行为/留出检查 | 判断最终补丁是否满足限定要求，不属于 LLM Agent |

审查问题必须给出允许的源码路径、行号、短原文引用和具体问题。程序检查该行确实存在，引用属于当前源码，而且审查角色本轮读过该行。引用一致不能保证语义判断正确，最终仍需要测试验证。

审查批准前必须读取每个修改文件。默认每轮最多 5 次审查模型调用，最多 2 轮审查；修复步数单独限制。超出预算或未得到明确批准时阻止交付。审查批准后若反例复核又改变补丁，会重新审查，避免旧批准应用到新补丁。

两个角色可以使用同一个模型服务，各自拥有独立提示、会话和权限。角色数不表示物理 GPU 数量。协作是否改善效果需要用同一批任务和相近总预算对照验证。

## 本机操作

在 `.` 下使用 PowerShell。

```powershell
# 启动 CPU 向量服务；本机配置位于 rag_runtime.json
.\Start-RAG.cmd
```

另开终端完成索引和检索。已有索引可以重复运行，未变更的文档直接复用向量。

```powershell
.\.venv\Scripts\python.exe rag_cli.py index
.\.venv\Scripts\python.exe rag_cli.py search "升级后修改选出的列不再更新原表" --mode vector
.\.venv\Scripts\python.exe rag_cli.py search "mode.use_inf_as_na 绘图异常" --mode hybrid
.\.venv\Scripts\python.exe rag_cli.py evaluate
```

网页使用原有 `Start-Web.cmd`，有本机配置时会尝试在后台启动向量服务。在“填写或修正任务参数”中选择检索方式、勾选“启用独立审查 Agent”。结果中可展开“资料检索与协作审查”，并下载完整执行与审查记录。

命令行运行仓库迁移示例。

```powershell
.\.venv\Scripts\python.exe repository_migration.py fixtures/repository-demo `
  --dependency packaging --old 21.3 --new 22.0 `
  --retrieval hybrid --team --steps 8 --review-steps 5 --team-rounds 2 `
  --env-file .env
```

仅比较检索策略时保持模型、任务、修复预算、是否启用审查一致；比较单/多 Agent 时还需报告总模型调用和 tokens。

## 输出与验证边界

- `report.json` 保存修复轨迹、每次资料召回的实际模式、排名与降级信息。
- `team_review.json` 保存审查轮次、只读工具记录、退回问题、批准时的补丁指纹、调用数和 tokens。
- `acceptance.json` 与 `verification.json` 仍是独立验收结果。审查通过不覆盖测试失败。
- `rag_cli.py evaluate` 的题目是人工编写的检索冒烟样本，指标为 Hit@1、Recall@3 和 MRR@3。不能用这组小样本直接推断实际修复任务成功率。
- `test_rag_team.py` 使用显式模型/embedding 测试替身验证权限、融合、缓存和状态交接，不表示真实模型质量。
- 真实 embedding 检索与真实 LLM 协作实验的结果应分别记录，不能与替身测试混称为模型成功率。

当前扩展没有进行模型微调、强化学习或线上大规模部署。

本轮的实际测试范围和结果见 验证记录（本地实验记录，未随公开版分发）。


## 可执行反例核验更新

审查角色现可用 probe 提交 JSON 函数调用，在隔离容器中对比原始旧环境与候选双版本输出。行为问题退回需要执行证据，模型的任意自然语言解释不被整体认证。详见 [功能说明](EXECUTABLE_COUNTEREXAMPLES.md) 与 检测结果（本地实验记录，未随公开版分发）。
