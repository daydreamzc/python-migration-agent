# Python 依赖迁移 Agent：中断恢复

## 持久化范围

网页任务不再只保存在内存。`artifacts/migration-jobs.sqlite3` 保存任务参数、进度、结果与尝试次数；浏览器保留的任务 ID 在服务重启后仍可查询。运行中的任务在下一次启动时标记为 interrupted，用户可以点击“恢复中断任务”。

源码准备、环境完成、失败发现阶段保存 `repository-state.json`。修复图在 decide、tool、review 节点完成后原子写入 `graph-checkpoint.json`，保存下一节点、图状态、已有操作记录、修改集合与文件摘要。

修复动作还使用 `tool-pending.json`：先写入目标文件修改前、修改后摘要，再执行编辑。若进程在写入补丁后、记录工具完成前退出，恢复时识别这次已应用的编辑，直接重跑双版本测试，不再次替换旧文本。

## 使用方式

网页：重启原有 `Start-Web.cmd`，读取上次任务后点击恢复按钮。

命令行：保留原来的源码和版本等参数，通过 run ID 指定恢复对象。

```powershell
cd .
.\.venv\Scripts\python.exe -B repository_migration.py D:\path\to\repo --dependency packaging --old 21.3 --new 22.0 --resume RUN_ID --env-file D:\path\to\.env
```

RUN_ID 是 `artifacts/repository-RUN_ID` 中的后缀。恢复需要沿用原模型、步数、检索与协作参数。已有完整环境和测试发现记录会被复用，修复从保存的下一节点继续。源代码、工作副本、配置或文件集合与检查点不一致时拒绝恢复。

网页新增 `POST /api/jobs/{id}/resume`。提交接口支持 Idempotency-Key；任务目录由操作系统文件锁保证同一时刻只有一个服务实例使用。

## 验证与边界

`test_migration_recovery.py` 在实际 Docker 双版本环境中：

1. 使用明确的离线模型替身提出一个编辑。
2. 真正写入候选源码，随后强制结束该测试子进程。
3. 重建控制器并恢复同一任务，禁止任何额外模型调用、禁止重新构建已完成环境。
4. 验证编辑不重复，原有双版本 pytest 和干净副本验收通过。

另有幂等键、任务目录互斥、进程重启状态、修改或配置变化拒绝测试。

检查点按图节点保存；独立审查员内部的一轮交互作为一个节点，进程在该节点中途退出时，这一轮的只读查询/探测可能重新执行。外部模型请求未返回即崩溃时，也不能保证服务端没有消耗额度。当前不承诺 HTTP exactly-once。

已有审查批准与补丁摘要绑定的约束仍生效。最终干净副本验收单独执行；若旧验收目录已存在，会创建新的验收目录，并通过 `verification-directory.json` 指向本次实际目录。

当前恢复不会自动执行 git 提交、推送或修改用户原始仓库。交付仍为补丁和验证记录。
