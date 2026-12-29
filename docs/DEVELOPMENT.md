# 开发手册

## 项目结构

项目使用 Python 3.9+ 和标准库，源码位于 `src/opencode_usage/`。安装版和独立版共用 `standalone.main`：`ocu` 无参数打开菜单，有参数使用命令行；`ocusage` 和 `python -m opencode_usage` 仍为兼容的命令行入口。

| 模块 | 职责 |
| --- | --- |
| `core.py` | 源库读取、累计台账、快照和命令行接口 |
| `menu.py`、`interaction.py` | 菜单、配置和设备身份 |
| `sync.py`、`automation.py` | 快照合并、同步状态和自动化流程 |
| `dashboard.py`、`dashboard.html`、`dashboard.css`、`dashboard.js`、`markdown.py`、`textboard.py` | 共享数据聚合、网页/Markdown 报告与终端文档看板；CSS/JS 源码资源在生成时内联，保持离线单文件 |
| `report_server.py` | 本机交互式看板、会话操作与报告刷新入口 |
| `web_actions.py` | 交互式看板的设置与维护动作，显式接收上下文和回调 |
| `profiling.py` | 刷新与诊断的分段计时 |
| `safety.py`、`locking.py`、`files.py` | 备份校验、恢复演练、进程锁和原子写入 |
| `paths.py`、`wsl_sqlite.py` | Windows / WSL 路径与数据库兼容 |
| `install.py`、`update.py` | 安装与程序更新 |

## 开发与验证

```sh
python3 -m pip install -e .
python3 -m unittest discover -s tests -v
git diff --check
```

Windows 编码兼容性可使用 `py -3 -X utf8=0` 运行测试。CI 覆盖多平台及非 UTF-8 环境；独立程序构建需手动触发。真实云盘跨设备传输、完整在线更新与正式独立发行仍需单独验收。

浏览器测试与 README 截图默认使用 Playwright 的无头 Chromium 和临时浏览器配置，不自动启动系统 Edge，也不修改浏览器的 `HOME`。开发环境可用 `python3 -m pip install playwright`、`python3 -m playwright install chromium --only-shell` 准备。运行 `PYTHONPATH=src python3 scripts/dashboard_screenshot.py` 可用虚构数据更新截图。若需指定 Chromium 兼容浏览器，测试使用 `OCU_BROWSER_PATH`，截图使用 `--browser`。

## 数据与兼容性约定

- 采集只读 OpenCode 数据库；会话管理通过 OpenCode 接口执行用户确认的重命名或删除，不直接写源数据库。累计台账按消息 ID 去重，创建时间、各项用量和原费用保留历史最大值；会话、提供商或模型冲突拒绝导入。
- 手动和 CLI 导出默认包含台账已有的标题、项目路径和设备来源；自动交换默认仅发布本机来源用量，不含标题和路径。
- 导入流程共享校验和事务合并，元数据按更新时间合并，空值不清空已有信息。成功消费内部收件箱，外部文件不删除。
- 每台设备维护独立台账，通过快照交换；Windows 与 WSL 共用工作目录时仅支持交替运行。
- 刷新生成 HTML、Markdown 和精简 `report.txt` 文档看板；CSV 按需生成。文档看板只读已生成快照，查看不触发采集或同步。报告、外部文件和保护备份不得随意清理。
- 保持零第三方运行时依赖；涉及真实台账、配置、设备身份或系统设置的操作应先取得明确授权。

## 开发规范

- 菜单与自动化复用同一采集、导入和报告流程；输入校验后再写入，避免重复读取与重复实现。
- 同一批次中的用量、设备来源和会话元数据须原子合并；明确反馈新增、更新、重复与失败。
- 先备份再执行可能修改台账的操作；迁移和清理只处理确认归属的文件，冲突、失败及未知文件保留。
- 安装或更新前检查入口冲突，不覆盖其他程序；保持 Windows 非 UTF-8 环境和 WSL 路径兼容。
- 界面与帮助保持一致，突出常用操作；隐私范围、同步状态和错误提示应清晰准确。
- 修改数据格式、同步或报表时补充回归测试；跨平台行为应区分自动测试结果与人工验收范围。
- 每日图表日期缩放、滑动与会话弹窗共用全局筛选后的消息，日期按报表时区和日历日计算，缺价须标明；避免真实浏览器或网络依赖的自动测试之外，另做交互与无障碍手工验收。
- 网页 token 缩写和费用精度须同时覆盖服务端首屏与浏览器筛选后的显示；每日趋势图的动态左边距须与缩放、平移及框选坐标一致。
- 每次更新版本必须同步 `pyproject.toml`、`src/opencode_usage/__init__.py` 和 README 的版本号；版本变更说明统一写入 `CHANGELOG.md`，不在 README 重复。检查快速入门、安装、帮助及受影响的配置/数据文档是否需要更新，确保菜单路径和兼容性说明与实际行为一致。版本一致性由自动测试检查，文档内容仍须人工核对。
- 不在源码、文档、测试或示例中写入真实凭据、个人路径或设备信息。

安装、报表配置及备份流程分别见[安装说明](INSTALLATION.md)、[自动化说明](AUTOMATION.md)和[数据说明](DATA_FLOW.md)。大规模台账的演进原则见[台账增长与扩展](SCALABILITY.md)。当前待办见[开发路线](ROADMAP.md)，临时交接见 [HANDOFF](HANDOFF.md)。
