# OpenCode Usage

[![CI](https://github.com/Deal23/opencode-usage/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/Deal23/opencode-usage/actions/workflows/tests.yml)

OpenCode Usage（OCU）在本机生成 OpenCode 用量报告。打开终端或网页看板，就能查看每个模型和会话用了多少 token，以及对应的参考费用。

当前版本 **0.2.9** · Python 3.9+ · Windows / macOS / Linux · 无第三方运行时依赖

## 主要功能

- **追踪用量**：分别统计输入、输出、推理和缓存 token。点击趋势图中的日期，可找出当天用量最高的会话。
- **核对费用**：按供应商或模型筛选，对照原始美元费用和人民币参考估算；无法估价时标为「缺价」，而不是免费。
- **合并多设备记录**：手动导入快照，或通过云盘交换。相同消息只计一次，仍可按设备查看；自动交换默认不带会话标题和项目路径。
- **管理本机会话**：在终端或交互式看板里进入、重命名或批量删除会话。删除对话不会清除已采集的用量历史。
- **留存报告与明细**：离线查看 HTML 或 Markdown 报告，导出 CSV 明细做分析。用量台账自动备份，可校验和恢复。

## 快速开始

1. **安装**：[下载源码 ZIP](https://github.com/Deal23/opencode-usage/archive/refs/heads/main.zip) 并解压，在 `install.py` 所在目录运行 `python3 install.py`（Windows：`py -3 install.py`）。
2. **看报告**：新开终端运行 `ocu` → `1` 刷新 → `v` 打开网页看板，或 `t` 查看终端报告。

## 看板预览

**终端面板**

![OCU 终端主菜单：刷新、数据、会话与设置](docs/images/terminal.svg)

**网页看板**

![OCU 网页看板：每日用量趋势与模型分布](docs/images/dashboard.png)

[使用指南](docs/QUICKSTART.md) · [安装与更新](docs/INSTALLATION.md) · [数据与备份](docs/DATA_FLOW.md) · [命令行与价格设置](docs/AUTOMATION.md) · [更新日志](CHANGELOG.md)
