# Python 依赖迁移 Agent

面向 Python 仓库的依赖升级辅助工具：在隔离环境中比较原有 pytest 结果，由 Agent 查源和修改副本，最后在干净副本中独立验收补丁。

## 已实现

- LangGraph 修复流程；源码检索、阅读、受限编辑、双版本测试和补丁交付。
- MCP 文档检索与 BM25/E5/RRF 混合检索。
- 独立审查 Agent、受限 Docker 可执行反例、源码引用校验与任务行为契约。
- FastAPI/Starlette 本机迁移工作台、任务账本、编辑日志及断点恢复。
- 两项目共享的模型请求节流、重试、额度冷却和日/批次预算。

## 快速运行

需要 Python 3.12 和已启动的 Docker Linux 引擎。安装依赖，复制 `.env.example` 为 `.env` 并填写模型配置：

```powershell
.venv/Scripts/python repository_migration.py fixtures/repository-demo --dependency packaging --old 21.3 --new 22.0 --env-file .env
```

演示仓库有原生 pytest 测试，会复现 packaging 删除 LegacyVersion 后的兼容性问题。模型仅能修改受限副本，不直接修改输入仓库。也可运行 `Start-Web.cmd` 打开本机工作台。

预设 xarray/seaborn 案例需先运行 `fetch_sources.py` 下载固定版本公开源码；其余历史预设包需要另行准备对应发行版。Docker 环境构建会安装依赖，实际测试容器禁网运行。

```powershell
.venv/Scripts/python -B -m unittest test_rag_team test_model_policy test_request_budget test_task_contracts test_repository_migration test_migration_web -q
```

完整 Docker 与中断恢复测试还可运行 `test_executable_probes`、`test_migration_integration`、`test_migration_recovery`。探测器仅支持受限同步模块级调用；类调用和任意 Python 代码不受支持，探测无结果不能被视为正确性证明。

## 环境与测试

使用 Python 3.12。创建虚拟环境后安装 `requirements.txt`。真实模型调用需自行配置 `.env`，不要提交密钥。默认配置项见 `.env.example`。RAG 的本地向量模型为可选依赖，安装与配置见相应 RAG 文档；默认 BM25 模式不需要下载模型。

```powershell
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt
```

工具执行、模型决策、程序核验分别记录。模拟模型测试验证执行路径，不代表真实模型效果。参见 [评测记录](docs/evaluation.md) 和 [请求预算](docs/request-budget.md)。

## 数据与公开范围

这是个人研究与求职展示项目。不要在未审查权限的情况下接入生产数据库、私有仓库或真实客户资料。第三方完整源码、模型权重和运行副本不随本仓库分发；需要时从相应官方发行源获取并遵守其许可证。项目尚未声明整体开源许可证。

[本次本地验证范围](docs/validation.md)
