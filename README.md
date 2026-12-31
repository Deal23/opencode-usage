# OpenCode Usage

[![测试状态](https://github.com/Deal23/opencode-usage/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/Deal23/opencode-usage/actions/workflows/tests.yml) · 当前版本 **0.3.0** · Python 3.9+ · Windows / macOS / Linux

OpenCode Usage（OCU）在本地汇总 OpenCode 的使用记录，可在终端或浏览器中查看各设备、模型和会话的 Token 用量与参考费用。运行时仅依赖 Python 标准库。

## 主要功能

| 功能 | 说明 |
| --- | --- |
| 用量分析 | 点选项目查看趋势、模型和会话明细；与上期比较 Token 和已知参考费用，展开模型增减，查看哪些会话贡献了变化。 |
| 模型分布 | 按日或小时查看各模型的 Token 和参考费用占比，可隐藏模型、查看单日排名或点选模型查看消息。 |
| 模型价格 | 在网页编辑价格、设置阶梯和折扣、预览导入冲突；可锁定消息单价或总费用，按条件重算历史并撤销。 |
| 费用对照 | 按供应商、模型、项目或设备对照原始费用与参考费用；另行登记订阅、充值、赠送与月预算。 |
| 跨设备汇总 | 手动导入或通过云盘交换快照，按消息去重并保留设备来源。自动交换默认不含会话标题和项目路径。 |
| 会话管理 | 在终端或交互式网页看板中进入、重命名或批量删除本机会话。开启隧道时，若能核对本机服务地址，仍可查看、进入会话，或确认后删除未运行的会话；若所选会话或其子会话正在运行，OCU 会拒绝删除。隧道下仍不允许重命名。删除会话不会清除已采集的用量记录。 |
| 离线报告 | 生成 HTML、Markdown 和纯文本报告，按需导出 CSV 明细；周报、月报可直接复制当前筛选的汇总数字，不带名称或路径。 |
| 备份与恢复 | 自动备份用量台账；可在看板创建完整备份并恢复到独立目录。 |

## 快速开始

1. [下载源码 ZIP](https://github.com/Deal23/opencode-usage/archive/refs/heads/main.zip) 并解压，在 `install.py` 所在目录运行安装命令：
   - **macOS / Linux**：`python3 install.py`
   - **Windows**：`py -3 install.py`
2. 在新终端运行 `ocu`，按提示选择本机数据库。选 `1` 刷新，再选 `v` 看网页或 `t` 看终端报告。只用一台设备不必设置同步。

不想修改终端的 PATH？在安装命令末尾加 `--no-path`，然后用安装器显示的完整命令启动。

`ocu --help` 查看命令，已有 `ocusage` 脚本仍可使用。需要升级时，选 **设置 → 更新**，只替换程序，不清理工作目录。

## 看板预览

### 终端面板

![终端主菜单中的刷新、数据、会话与设置入口](docs/images/terminal.svg)

### 网页看板

![网页看板：顶部筛选范围和本期用量，中间并列展示每日趋势与活跃时段，下方按项目、模型和会话查看明细](docs/images/dashboard.png)

## 相关文档

[使用指南](docs/QUICKSTART.md) · [安装与更新](docs/INSTALLATION.md) · [数据与备份](docs/DATA_FLOW.md) · [自动化与价格设置](docs/AUTOMATION.md) · [更新日志](CHANGELOG.md)
