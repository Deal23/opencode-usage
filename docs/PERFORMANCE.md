# 性能基线与观察指标

0.2.6 起，刷新和诊断会记录分段耗时，用于判断台账增长是否开始影响交互。性能数据只包含阶段名称、毫秒数和规模指标，不包含消息正文、标题、项目路径或设备身份。

## 查看耗时

```sh
ocusage sync --no-open --json
ocusage doctor --json
```

刷新结果的 `timings_ms` 会写入 `.state/last-sync.json` 和同步日志，阶段包括 `backup`、`setup`、`collect`、`local_diff`、`import`、`publish`、`reference_costs`、`report` 和 `total`。诊断结果包含源库、台账、备份与报告的检查耗时，以及 `scale` 中的台账/报告字节数、台账行数、备份数量与总字节数；指标读取失败不会把正常诊断变成失败。耗时用于趋势观察，不适合作为跨机器性能排名。

## 合成台账基线

```sh
PYTHONPATH=src python3 scripts/performance_baseline.py --quick
PYTHONPATH=src python3 scripts/performance_baseline.py --rows 10000 --rows 100000
PYTHONPATH=src python3 scripts/performance_baseline.py --rows 100000 --rows 500000
```

脚本在临时目录中生成虚构数据，依次执行采集、备份、参考费用计算和报告生成，输出 JSON。每个规模包含消息数、台账/报告/备份字节数、备份数量、只读备份校验耗时、各阶段耗时和错误列表；不会在基线中执行真实恢复。它不读取真实台账，也不会修改用户工作目录。

建议记录：

- 消息数与 `ledger.db` 字节数。
- 采集、备份、价格计算、报告生成和总耗时。
- `report.html` 字节数。
- 备份字节数与恢复演练耗时。

### 0.2.6 合成基线示例

2026-12-09 在本机使用虚构数据运行 `--rows 100000 --rows 500000`，所有阶段成功：

| 消息数 | 台账 | 报告 HTML | 备份 | 刷新总耗时 | 报告生成 |
|---:|---:|---:|---:|---:|---:|
| 100,000 | 34.7 MB | 44.2 MB | 11.4 MB | 3.30 s | 1.63 s |
| 500,000 | 173.8 MB | 220.7 MB | 57.1 MB | 17.78 s | 9.18 s |

耗时取决于机器、磁盘和价格规则，仅用于观察增长趋势。该样本中 10 万条报告的 HTML 已超过 25 MB 参考阈值，说明下一版本应优先验证“汇总 + 按需明细”，而不是继续堆叠前端优化。

## 何时进入下一阶段

参考阈值见[台账增长与扩展](SCALABILITY.md#建议观察阈值)。达到阈值后，优先增加汇总表和按需明细；不要直接更换数据库、拆分原始消息表或引入外部服务。
