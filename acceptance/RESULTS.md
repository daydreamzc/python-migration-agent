# pandas 迁移补丁的行为验收

在五个任务的 11 份补丁上，新验收拦下 6 份不完整补丁，放行 5 份符合限定要求的补丁。原验收放行了其中一份漏掉锚定周期的 QuantStats 补丁。新留出输入复现了这项遗漏。

## 设计

项目给五个迁移任务定义了 27 个可执行场景。每个场景有名称、输入和可观察的预期结果。检查在候选源码上分别使用 pandas 2.3.3 和 3.0.0 执行。修复阶段和反例复核阶段都在此之前完成。

- 普通行为要求两个版本分别满足同一份断言。例如，日期超出范围时应抛出保留原日期范围的 ValueError。
- 明确允许跨版本变化的行为分别检查各版本的预期。xarray 的默认字符串索引可以改变底层类型，坐标、标签和值仍须符合任务。
- 每个场景单独记录结果。其他场景失败后，同一项目的后续场景仍会执行。运行超时、pandas 版本错误或缺少结构化结果时，状态为「缺少证据」。现有可见和留出检查及行为目录的必需项全部通过，补丁才通过最终验收。Agent 入口同时检查修复和反例复核状态。

[Agent 入口报告](../artifacts/xarray-813772dc9534/acceptance.md) · [缺少证据的模拟结果](../artifacts/xarray-ad31c25039d8/acceptance.md)

## 数据与结果

采用此前保留的八份补丁，并为 QuantStats 与 ta 构造三份对照补丁。运行前保存全部候选、预期、镜像 ID 和检查脚本指纹。额外留出脚本换用了独立日期与输入，先校准原始源码在旧环境的行为，再在补丁验收完成后单独运行。额外留出结果只用于这次评估。

| 项目 | 补丁 | 原验收 | 新验收 | 行为报告 |
|---|---|---|---|---|
| mplfinance | 仅修复晚于末日 | 拦截 | 拦截 | [早于首日失败](../artifacts/mplfinance-01a010964cca/acceptance.md) |
| mplfinance | 修复两侧日期边界 | 通过 | 通过 | [日期边界全过](../artifacts/mplfinance-de80746137ba/acceptance.md) |
| QuantStats | 修复月、季及 Y | 拦截 | 拦截 | [年度、倍数及锚定失败](../artifacts/quantstats-011ea092881b/acceptance.md) |
| QuantStats | 支持常见别名和 2Q | 通过 | 拦截 | [锚定及组合周期失败](../artifacts/quantstats-a6bfe85965de/acceptance.md) |
| QuantStats | 支持本轮检查的锚定与倍数组合 | 通过 | 通过 | [周期检查全过](../artifacts/quantstats-5e82c72d93cc/acceptance.md) |
| ta | 仅把初始值转成浮点 | 拦截 | 拦截 | [前两期高点限制触发时日期索引被破坏](../artifacts/ta-50fb949483da/acceptance.md) |
| ta | 同时修复高点分支的按位置赋值 | 通过 | 通过 | [走势和值与索引全过](../artifacts/ta-0998b25144c5/acceptance.md) |
| xarray | 未保留缺失标记 | 拦截 | 拦截 | [字符串索引行为失败](../artifacts/xarray-eed2de83833d/acceptance.md) |
| xarray | 保留字符串索引与缺失标记 | 通过 | 通过 | [预期类型变化已验证](../artifacts/xarray-2602db7aee6c/acceptance.md) |
| seaborn | 仅移除废弃设置 | 拦截 | 拦截 | [正负无穷处理失败](../artifacts/seaborn-a834acd66966/acceptance.md) |
| seaborn | 过滤非有限值并保留输入 | 通过 | 通过 | [折线检查全过](../artifacts/seaborn-0203a77208fd/acceptance.md) |

| 验收方式 | 漏放不完整补丁 | 误拦符合要求的补丁 |
|---|---:|---:|
| 原有可见与留出检查 | 1/6 | 0/5 |
| 加入按行为验收 | 0/6 | 0/5 |

新的 QuantStats 留出用了 A-SEP、3Q-FEB 和 2M。仅支持常见别名的候选在 A-SEP 处失败，正例通过全部三项。ta 的新留出使用有间隔的日期索引和另一组走势，仅转成浮点的补丁在新版产生数字索引标签和额外行，按位置赋值的正例通过。

[冻结清单](../artifacts/acceptance-e23bfc0e14/manifest.json) · [旧版留出校准](../artifacts/acceptance-e23bfc0e14/calibration.json) · [逐案数据和留出日志](../artifacts/acceptance-e23bfc0e14/results.json)

## 实施中遇到的问题

- 只给 ta 一段普通下降行情，容易检验到下降走势却错过真正的高点分支。输入现在安排为进入下降趋势后，前两期的高点 19 大于当前计算值 12.94，明确触发高点限制。检查同时要求数值正确、原日期索引完整、输入保持原样。
- 现有 QuantStats 留出覆盖了默认季度、年度与倍数周期。只列有限个别名的补丁也能通过它。把锚定维度及其与倍数的组合设成单独验收项后，报告能指出具体缺失的组合。
- xarray 的 dtype 变化来自迁移约定。对照时明确旧版预期的 object 和新版预期的 StringDType，用相同的坐标和值要求检查两个版本，避免把允许的变化当成回归。

本轮衡量的是五个预定义迁移任务的验收质量。通过结论以报告列出的场景为范围。额外留出只覆盖 QuantStats 与 ta。需要复现时，在项目根目录运行 `python -B -m acceptance.validation.run`，使用现有发行版、历史补丁和 Docker 镜像即可。
