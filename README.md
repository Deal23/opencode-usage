# OpenCode Usage

[![CI](https://github.com/Deal23/opencode-usage/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/Deal23/opencode-usage/actions/workflows/tests.yml)

OpenCode Usage（OCU）在本机统计 OpenCode 的 token 用量和参考费用，也能将多台设备的记录合并到一份报告。

当前版本 **0.2.9** · Python 3.9+ · Windows / macOS / Linux · 无第三方运行时依赖

## 主要功能

- **用量看板**：按日期、设备、供应商或模型筛选，查看用量趋势、活跃时段和每个会话的参考费用。
- **多设备汇总**：手动导入或通过云盘交换快照，自动去重并保留设备来源。自动交换默认不含会话标题和项目路径。
- **离线报告**：生成可离线打开的 HTML 看板、Markdown 和终端文本报告，按需导出 CSV 明细。
- **会话管理**：进入、重命名或批量删除本机的 OpenCode 会话。
- **备份与恢复**：自动备份用量台账，支持压缩、校验和恢复演练。

## 看板预览

![OCU 看板：每日用量趋势与模型分布](docs/images/dashboard.png)

## 快速开始

克隆仓库或[下载源码 ZIP](https://github.com/Deal23/opencode-usage/archive/refs/heads/main.zip) 并解压。在源码目录运行 `python3 install.py`（Windows：`py -3 install.py`）。

安装后在新终端运行 `ocu`，选 `1` 刷新数据，再选 `v` 打开网页看板，或选 `t` 查看终端报告。

[使用指南](docs/QUICKSTART.md) · [安装与更新](docs/INSTALLATION.md) · [数据与备份](docs/DATA_FLOW.md) · [命令行与价格设置](docs/AUTOMATION.md) · [更新日志](CHANGELOG.md)
