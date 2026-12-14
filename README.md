# OpenCode Usage

[![CI](https://github.com/Deal23/opencode-usage/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/Deal23/opencode-usage/actions/workflows/tests.yml)

轻量的 OpenCode 用量统计与跨设备汇总工具，支持 Windows、macOS 和 Linux，**零第三方运行时依赖**。

- 本地 HTML 看板、Markdown 报告和按需导出的 CSV 明细。
- 多设备快照合并、来源追踪和重复消息去重。
- 自动备份、SHA256 校验、临时目录恢复演练、同步状态与命令行自动化。

当前版本 **0.2.9**

本版修复了云盘仅更新时间戳时可能出现的备份校验误报；文件内容、配套 JSON 或文件身份异常时仍会停止，不会因此删除旧备份。

可以用 gzip 压缩**新建的 SQLite 在线备份**（`compress_backups`），不改写正在使用的 `ledger.db`，不改变表结构，也不自动清理历史消息。备份、本地导出和交换快照的三个压缩开关互相独立，默认均关闭。gzip 不是加密；OCU 使用 Python 标准库，Windows 不需要 `gzip.exe`、WSL 或 7-Zip。新生成的离线 HTML 看板也会更小，保留全部明细，仍可直接打开。

## 看板预览

![OpenCode Usage 看板示例](docs/images/dashboard.png)

查看用量趋势、活跃时段，以及模型、项目、会话和设备明细。供应商和模型支持弹窗多选与排除筛选；每日趋势支持缩放、平移和按日期查看会话；点击模型分布可查看供应商明细。

## 安装

需要 Python 3.9+。通过 Git 下载源码：

```sh
git clone https://github.com/Deal23/opencode-usage.git
cd opencode-usage
```

或在仓库页面选择 **Code → Download ZIP**，解压后进入源码目录。

运行安装命令：

```sh
python3 install.py       # macOS / Linux
py -3 install.py         # Windows
```

按提示刷新终端后运行 `ocu`。Linux 缺少 venv 时需安装 `python3-venv`。更多信息见[安装、更新与卸载](docs/INSTALLATION.md)。

## 终端面板

首次运行设置设备名称，通过菜单刷新报告、管理数据或调整设置：

![OCU 终端操作面板](docs/images/terminal.svg)

- **1 刷新**：更新统计和报告，并将累计快照导出到 `exports/`。
- **v 可视化报告**：打开网页看板，可筛选用量、管理本机会话及调整设置。交互操作需要保持 OCU 运行；直接打开 HTML 为只读模式。
- **t 文档报告**：在终端查看用量概览，适合 Linux / SSH；使用 `less` 分页时按 `q` 退出。
- **3 会话**：进入、重命名或批量删除 OpenCode 会话。
- **2 数据**：导入或导出快照、导出 CSV、配置同步或维护[模型参考价格](docs/AUTOMATION.md#模型价格维护手册)。

看板顶部可刷新报告；如需交互输入，请返回终端。看板右上角可检查更新或进入设置，更新或迁移后重新运行 OCU。

## 多设备汇总

- **手动：** 各设备刷新后复制 `exports/` 中的快照，在汇总设备导入。
- 终端的 **数据 → 导出快照** 或网页的 **设置 → 数据与维护** 可指定文件路径或已有目录，选择完整快照或仅用量；留空时导出到 `manual-exports/`，不会覆盖已有文件。
- 可在终端 **设置 → 偏好** 或网页 **设置 → 数据与维护** 修改默认快照导出目录。设置后手动导出和刷新自动导出均使用该目录；自定义目录中的旧文件不会自动清理。留空恢复默认位置。
- **自动：** 各设备使用独立工作目录，在 **数据 → 同步** 设置同一个云盘交换目录。格式和内容均未变时，每次发布只读回一次已有快照（gzip 只解压一次），不重写。刷新发布成功时显示格式和实际文件大小；云盘负责传输。
- **本地压缩：** 在 **设置 → 偏好 → 压缩本地导出** 开启 gzip，或只为某次手动导出指定 `usage.snapshot.json.gz`。新版可直接导入，无需手动解压。
- **交换压缩：** **数据 → 同步设置 → 压缩交换快照** 只决定本机发布的格式。0.2.7 起无需开启压缩即可接收 gzip；0.2.6 及更早版本只识别 `.snapshot.json`，请等所有接收设备升级后再改发 gzip。
- **价格规则：** 在终端 **数据 → 同步设置 → 价格同步文件** 或网页 **设置 → 同步设置** 指定已有的 JSON 规则数组文件。各设备可使用各自的本地路径指向同一同步文件；保存设置和刷新时合并 `model-prices.json`。追加模式遇到同键冲突会停止；覆盖模式以同步文件为准替换同键规则并备份本地价格。Linux 也可直接输入文件路径。该功能不包含内置规则或 `reverix-prices.json`。
- 也可选择 **直接使用价格文件**：首次设置时合并本地规则，之后直接读取并维护指定文件；可指向云盘本机路径。文件不可用时不会自动使用本地旧副本，切回本地需确认。本地副本只在切换时合并，可能过期；多设备不要同时编辑共享文件。
- 价格规则保存在工作目录的 `prices/model-prices.json`；旧价格规则在首次启动时备份并迁移。复制工作目录时该文件会一同复制；不同设备的价格不会随程序更新自动同步。已保存的参考费用不会仅因价格更新而重算；消息用量实际增加时会重新计算。
- 新参考费用优先使用 OpenCode 配置中当日有效的完整模型价格，缺失时读取工作目录价格文件；历史日期不使用当前配置回填。[价格读取规则](docs/AUTOMATION.md#价格读取优先级)。
- 价格同步还可选择 **整体替换**：本地规则完全以同步文件为准，替换前备份到工作目录的 `backups/`；不会删除其他文件。

## 数据与隐私

- 采集时只读源数据库；累计数据与报告默认保存在 `~/.local/share/ocusage/`。
- 刷新生成的本地快照包含完整信息；自动交换默认不包含标题和项目路径。
- 用 `ocusage doctor --json` 查看台账与备份占用。`scale.ledger_free_bytes` 表示台账内可复用的 SQLite 页所占字节，不是磁盘剩余空间。其他指标见[台账增长与扩展](docs/SCALABILITY.md#建议观察指标)。
- 要压缩新备份，在终端 **设置 → 高级 → 备份与恢复** 按 `z` 切换“压缩新台账备份”，网页入口是 **设置 → 数据与维护**。请将 `.db.gz` 与配套的 `.db.json` 一起保存；0.2.7 及更早版本只识别 `.db` 备份。校验、恢复演练与完整工作目录备份见[备份与恢复](docs/DATA_FLOW.md#备份与恢复)。
- 程序更新后首次启动会迁移已知旧状态文件和价格文件；新旧位置内容相同时将旧副本归档到 `backups/legacy-files/`，内容不同时保留两份并提示处理。源码仓库仅在运行 `install.py --update` 且工作区干净时，按解析出的固定提交 SHA 快进更新；不会自动删除未跟踪或未知文件。程序内更新锁定同一提交并核对文件树与 ZIP SHA256。
- 程序内更新不会创建新的源码仓库或工作目录：临时下载构建后通过 pip 替换已安装程序。每次选择覆盖删除或归档工作目录其他内容，保留台账、设备身份、价格、配置、迁移标记和 `backups/`；归档移至 `backups/` 并提示自行清理。覆盖会删除手动导出和未知文件，外部目录不受影响。Windows 后台更新在下次启动确认成功后执行清理。

## 文档与开发

- [第一次使用与常见问题](docs/QUICKSTART.md) · [安装与卸载](docs/INSTALLATION.md)
- [数据流、备份与恢复](docs/DATA_FLOW.md) · [台账增长与扩展](docs/SCALABILITY.md) · [性能基线](docs/PERFORMANCE.md) · [同步验收](docs/SYNC-ACCEPTANCE.md) · [自动化与报表设置](docs/AUTOMATION.md)
- [变更说明](CHANGELOG.md) · [开发手册](docs/DEVELOPMENT.md) · [开发路线](docs/ROADMAP.md) · [MIT License](LICENSE)

```sh
python3 -m pip install -e .
python3 -m unittest discover -s tests -v
```
