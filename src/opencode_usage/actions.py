"""Small reusable presentation workflows, independent of the menu loop."""
from datetime import datetime
from pathlib import Path
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import webbrowser

from . import core
from .files import file_stamp, snapshot_file_info
from .interaction import DEFAULT_COMPRESS_EXPORTS, compression_enabled, custom_export_retention, state
from .paths import export_directory, local_path
from .terminal import notice
from .workspace import state_path


def export_filename(device_name, compressed=DEFAULT_COMPRESS_EXPORTS, directory=None):
    """Generate a portable name, avoiding existing files in the chosen directory."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', '_', device_name).strip(' .')[:80] or 'device'
    base = f'usage-{name}-{datetime.now():%Y%m%d-%H%M%S}'
    suffix = '.snapshot.json.gz' if compressed else '.snapshot.json'
    if directory is not None:
        candidate = Path(directory)/(base + suffix)
        if candidate.exists() or candidate.is_symlink():
            from uuid import uuid4
            base += '-' + uuid4().hex
    return base + suffix


def export_snapshot(home, device, device_name, destination=None, include_metadata=True, compressed=DEFAULT_COMPRESS_EXPORTS):
    """Export a manual snapshot without replacing or pruning existing files."""
    from .paths import local_path
    dest = local_path(destination) if destination else Path(home)/'manual-exports'
    if not destination or dest.is_dir():
        dest = dest/export_filename(device_name, compressed, directory=dest)
    if dest.exists() or dest.is_symlink():
        raise ValueError(f'目标已存在，未覆盖：{dest}')
    core.export(core.DEFAULT_LEDGER, device, dest, device_name, include_metadata=include_metadata)
    return dest.resolve()


AUTO_EXPORT_NAME = re.compile(r'usage-(?:(?:.+-)?\d{8}-\d{6}(?:-[0-9a-f]{32})?|\d{8}T\d{12}Z)\.snapshot\.json(?:\.gz)?')


def _export_version(path, device):
    """Require a stable verified read; retry once if only filesystem times changed."""
    from .sync import read_publication
    before = file_stamp(path)
    first = None
    for _ in range(2):
        info = read_publication(path, device)
        if info is None:
            raise ValueError(f'快照无有效导出时间：{path.name}')
        after = file_stamp(path)
        # A shared filesystem can settle ctime/mtime on the first read. Never
        # retry a missing file or a change to its device, inode, mode or size.
        if before is None or after is None or before[:4] != after[:4]:
            raise ValueError(f'快照在校验时被替换或属性发生变化：{path.name}')
        if first is not None and info != first:
            raise ValueError(f'快照内容或导出时间在校验时发生变化：{path.name}')
        if before == after:
            return info, after
        first, before = info, after
    raise ValueError(f'快照时间戳持续变化，请稍后重新刷新：{path.name}')


def _previous_export(receipt, folder, device, managed):
    if not isinstance(receipt, dict) or not isinstance(receipt.get('path'), str) or receipt.get('managed') is not managed:
        return None, None
    path = Path(receipt['path'])
    if path.parent != folder or not AUTO_EXPORT_NAME.fullmatch(path.name):
        return None, None
    try:
        info, stamp = _export_version(path, device)
        if all(info[key] == receipt.get(key) for key in ('content_hash', 'exported_at')):
            return path, stamp
    except (OSError, ValueError):
        pass  # Never adopt or remove an unverified file, even if its name looks right.
    return None, None


def _prune_exports(folder, device, receipt, latest_stamp, verified, history=None):
    """Only the dedicated workspace directory permits discovery by filename."""
    from .safety import _redirects_path
    latest = Path(receipt['path'])
    cutoff = datetime.fromisoformat(receipt['exported_at'])
    try:
        if (_redirects_path(folder.lstat()) or folder.resolve() != latest.parent
                or (history is not None and folder.absolute() != latest.parent)):
            return
        candidates = (latest.parent.iterdir() if history is None else
                      (latest.parent/name for name in list(history) if Path(name).name == name))
        for path in candidates:
            if path == latest or not AUTO_EXPORT_NAME.fullmatch(path.name):
                continue
            try:
                entry = path.lstat()
                if not stat.S_ISREG(entry.st_mode) or _redirects_path(entry) or entry.st_nlink != 1:
                    continue
                if history is not None:
                    record = history[path.name]
                    if not isinstance(record, dict) or record.get('stamp') != list(file_stamp(path) or ()):
                        continue
                info, stamp = verified[path] if path in verified else _export_version(path, device)
                if history is not None and (record['stamp'] != list(stamp) or any(
                        record.get(k) != info[k] for k in ('content_hash', 'exported_at'))):
                    continue
                if stamp == latest_stamp or datetime.fromisoformat(info['exported_at']) > cutoff:
                    continue
                retained = latest.lstat()
                if (_redirects_path(folder.lstat()) or folder.resolve() != latest.parent
                        or _redirects_path(retained) or retained.st_nlink != 1 or file_stamp(latest) != latest_stamp):
                    return  # A cloud client may have replaced the directory or the retained file.
                if path.lstat().st_nlink == 1 and file_stamp(path) == stamp:
                    path.unlink()
                    if history is not None:
                        history.pop(path.name, None)
            except FileNotFoundError:
                if history is not None and not path.exists():
                    history.pop(path.name, None)
            except (OSError, ValueError, RecursionError) as exc:
                notice(f'旧导出未清理：{path.name} · {exc}', 'warn')
    except OSError as exc:
        notice(f'旧导出未清理：{folder} · {exc}', 'warn')


def _custom_export_history(receipt, folder, previous, stamp):
    """Keep local ownership evidence; manual exports use the same filename pattern."""
    if not (isinstance(receipt, dict) and receipt.get('managed') is False
            and isinstance(receipt.get('path'), str) and Path(receipt['path']).parent == folder):
        return {}
    history = dict(receipt['history']) if isinstance(receipt.get('history'), dict) else {}
    if previous is not None and receipt.get('stamp', list(stamp)) == list(stamp):
        history[previous.name] = dict(stamp=list(stamp), content_hash=receipt['content_hash'],
                                      exported_at=receipt['exported_at'])
    return history


def _save_export_receipt(home, config, saved):
    core.atomic_json(Path(home)/'menu-config.json', dict(config, last_auto_export=saved))
    config['last_auto_export'] = saved


def auto_export(home, ledger, device, config):
    """Reuse unchanged full exports and keep the latest verified managed snapshot."""
    folder = export_directory(home, config)  # Recheck privacy even on a cache hit.
    compressed = compression_enabled(config, 'compress_exports')
    managed = not config.get('export_dir')
    keep_latest = custom_export_retention(config)
    receipt = config.get('last_auto_export')
    previous, stamp = _previous_export(receipt, folder, device, managed)
    data = core.export_data(ledger, device, config['device_name'], include_metadata=True)
    digest = data['content_hash']
    reused = (previous is not None and (previous.suffix == '.gz') == compressed
              and receipt['content_hash'] == digest and file_stamp(previous) == stamp)
    if reused:
        dest, new_stamp = previous, stamp
        del data
    else:
        dest = core.export_target(ledger, folder/export_filename(config['device_name'], compressed, directory=folder))
        if dest.exists() or dest.is_symlink():
            raise ValueError(f'导出目标已存在，未覆盖：{dest}')
        exported_at = data['exported_at']
        core.atomic_json(dest, data, compress=compressed)
        del data  # Release the ledger payload before reading back the saved file.
        current, new_stamp = _export_version(dest, device)
        if current['content_hash'] != digest or current['exported_at'] != exported_at:
            raise ValueError(f'新导出内容校验失败，已保留旧快照：{dest.name}')
        saved = dict(path=str(dest), managed=managed, content_hash=digest, exported_at=exported_at)
        if not managed:
            saved.update(stamp=list(new_stamp), history=_custom_export_history(receipt, folder, previous, stamp))
        _save_export_receipt(home, config, saved)
    if managed or keep_latest:
        # Only the default directory can be scanned. A custom directory may also
        # contain manual exports, archives and cloud copies with identical names/content.
        saved = config['last_auto_export']
        verified = {previous: (receipt, stamp)} if previous is not None else {}
        if managed:
            _prune_exports(Path(home)/'exports', device, saved, new_stamp, verified)
        elif isinstance(saved.get('history'), dict) and saved['history']:
            remaining = dict(saved['history'])
            _prune_exports(local_path(config['export_dir']), device, saved, new_stamp, verified, remaining)
            if remaining != saved['history']:
                _save_export_receipt(home, config, dict(saved, history=remaining))
    final_stamp = file_stamp(dest)
    if final_stamp != new_stamp:
        raise ValueError(f'完整快照在校验后发生变化，请重新刷新：{dest.name}')
    info = snapshot_file_info(dest, final_stamp)
    label = '内容未变，已复用完整累计快照' if reused else '已导出完整累计快照'
    notice(f'{label}（{snapshot_storage_label(info)}）：{dest}', 'ok')
    notice('快照包含已有会话标题和项目路径，请仅交给可信设备。', 'warn')
    return dict(export=str(dest), export_info=info, export_reused=reused)


def snapshot_storage_label(info):
    name = 'gzip' if info['format'] == 'gzip' else 'JSON'
    return f"{name} · {info['bytes']:,} 字节"


def export_summary(path, complete=True):
    data = core.read_snapshot(path)
    rows, sessions = data['records'], data.get('sessions', [])
    sids = {r['session_id'] for r in rows}
    titled = sum(bool(s.get('title')) for s in sessions)
    projects = sum(bool(s.get('project')) for s in sessions)
    attributed = sum(bool(data.get('sources', {}).get(r['message_id'])) for r in rows)
    mode = '完整合并快照（含标题/路径隐私）' if complete else '仅用量快照（不能补齐标题/项目）'
    storage = snapshot_storage_label(snapshot_file_info(path))
    return (f'{mode} · {storage} · {len(rows):,} 条消息 · 来源 {attributed}/{len(rows)} 条 · '
            f'标题 {titled}/{len(sids)} 会话 · 项目 {projects}/{len(sids)} 会话；仅包含台账已有信息，不含正文或密钥。')


def choose_paths(directory=False):
    """Optional native picker; terminal-only installations need no Tk dependency."""
    root = None
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        if directory:
            value = filedialog.askdirectory(title='选择目录')
            return [Path(value)] if value else []
        # Aqua Tk can abort the process when a filter has a compound extension.
        filetypes = [('JSON', '*.json'), ('gzip', '*.gz')] if sys.platform == 'darwin' else [
            ('OCU 快照', ('*.snapshot.json', '*.snapshot.json.gz')), ('JSON', '*.json'), ('gzip', '*.gz')]
        return [Path(p) for p in filedialog.askopenfilenames(title='选择快照，可多选', filetypes=filetypes)]
    except (ImportError, RuntimeError, OSError) as exc:
        notice(f'文件选择不可用，请输入路径：{exc}', 'warn')
        return []
    except Exception as exc:
        # TclError is unavailable to import when Tk itself is not installed.
        if type(exc).__name__ != 'TclError':
            raise
        notice('当前环境没有图形文件选择器，请输入路径。', 'warn')
        return []
    finally:
        if root is not None:
            root.destroy()


def price_imported_usage(home, result):
    if result['added'] or result['updated']:
        from .reference_costs import refresh
        try:
            refresh(home/'ledger.db', home)
        except (OSError, ValueError, sqlite3.Error) as exc:
            raise ValueError(f'用量已合入，但参考费用更新失败：{exc}；请修正后刷新。') from exc


def preview(source, ledger):
    data = source if isinstance(source, dict) else core.read_snapshot(source)
    rows = data['records']
    existing = state(ledger)
    counts = dict(added=0, updated=0, same=0, conflicts=0)
    for row in rows:
        counts[core.compare(row, existing.get(row['message_id']))] += 1
    from .reporting import settings
    tz = settings(Path(ledger).parent)['tz']
    dates = [datetime.fromtimestamp(r['created_ms']/1000, tz).strftime('%Y-%m-%d') for r in rows]
    return dict(device=data.get('device_name') or data['device'], count=len(rows),
                start=min(dates, default='—'), end=max(dates, default='—'),
                metadata=bool(data.get('sessions')), **counts)


def open_directory(path):
    return open_path(path, directory=True)


def open_path(path, directory=False):
    """Use native Windows associations and keep launch errors non-fatal."""
    path = Path(path).resolve()
    try:
        if not path.exists():
            raise FileNotFoundError(str(path))
        if os.name == 'nt':
            os.startfile(str(path))
            return True
        if not directory:
            headless = sys.platform.startswith('linux') and not (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY'))
            if not headless and webbrowser.open(path.as_uri()):
                return True
        elif sys.platform == 'darwin':
            subprocess.run(['open', str(path)], check=True)
            return True
        elif os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY'):
            opener = shutil.which('xdg-open')
            if opener:
                subprocess.run([opener, str(path)], check=True)
                return True
    except (OSError, subprocess.SubprocessError, webbrowser.Error) as exc:
        notice(f'无法打开{"目录" if directory else "报告"}：{exc}', 'warn')
    notice(f'{"目录" if directory else "HTML"}：{path}（请手动打开）', 'warn')
    return False


def view_report(home, refresh=None, settings=None, active=None, session_action=None):
    home = Path(home)
    page = home/'reports/report.html'
    if page.exists():
        if sys.platform.startswith('linux') and not (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')):
            open_path(page)
            return
        try:
            from .report_server import start
            url = start(page, refresh=refresh, settings=settings, active=active, session_action=session_action)
            if not webbrowser.open(url):
                notice(f'请在浏览器打开：{url}', 'warn')
            notice('交互式看板仅在 OCU 运行期间可用；直接打开 HTML 时为只读。')
        except (OSError, webbrowser.Error) as exc:
            notice(f'交互式看板启动失败：{exc}；将打开只读报告。', 'warn')
            open_path(page)
    else:
        notice('尚无报告，请先更新统计。', 'warn')


def view_textboard(home):
    """View the saved snapshot without collecting, syncing or opening a browser."""
    from .terminal import compatible, paint, supports_color
    from .textboard import display_lines
    path = Path(home)/'reports/report.txt'
    if not path.is_file():
        notice('尚无文档看板，请在主菜单选 1 刷新生成。', 'warn')
        return
    width = max(1, shutil.get_terminal_size((80, 24)).columns - 2)
    color = sys.stdin.isatty() and supports_color()
    lines = []
    for line in display_lines(path.read_text(encoding='utf-8'), width):
        style = None
        if line.startswith(('OCU  /', '── ')):
            style = '1;36'
        elif line.startswith(('范围 ', '模型 / 供应商 ', '会话标题 ', '累计总览', '累计 ')):
            style = '1'
        lines.append(paint(line, style) if color and style else line)
    text = '\n'.join(lines) + '\n'
    less = shutil.which('less')
    if less and sys.stdin.isatty() and sys.stdout.isatty() and os.environ.get('TERM') != 'dumb':
        notice('文档报告：方向键 / 空格翻页，按 q 返回主菜单。')
        try:
            subprocess.run([less, '-X', *(['-R'] if color else [])], input=compatible(text), text=True,
                           env=dict(os.environ, LESSSECURE='1'), check=True)
            return
        except (OSError, subprocess.SubprocessError) as exc:
            notice(f'分页不可用，直接显示：{exc}', 'warn')
    if sys.stdin.isatty() and sys.stdout.isatty():
        notice('文档报告：显示完毕后按回车返回主菜单。')
    print(compatible(text), end='')
    if sys.stdin.isatty() and sys.stdout.isatty():
        from .terminal import prompt
        prompt('回车返回主菜单：')


def summary(home):
    path = state_path(home, 'report-status.json')
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        from .sync import status
        devices = status(home)['devices']
        stale = sum(bool(d.get('stale')) for d in devices.values())
        text = f"报告 {data['at']} · {data['records']:,} 条 · {data.get('tokens', 0)/1e6:.1f}M token"
        warnings = []
        if data.get('failures'):
            warnings.append(f"{data['failures']} 份导入失败")
        if stale:
            warnings.append(f'{stale} 台超过 24 小时未检查/无新快照')
        return text + ('\n注意：' + ' · '.join(warnings) if warnings else '')
    except (OSError, ValueError, KeyError, TypeError):
        return '尚无报告 · 选 1 生成第一份报告'


def show_report(device, local_sessions=None, open_report=None):
    try:
        return generate_report(device, local_sessions, open_report=open_report)
    except (ValueError, OSError, sqlite3.Error) as exc:
        notice(f'报告生成未完成：{exc}；已保存的台账未回退，可稍后重试。', 'error')


def generate_report(device, local_sessions=None, open_report=None):
    from . import dashboard
    from .interaction import configuration, local_source_enabled
    from .paths import local_path
    home = core.DEFAULT_LEDGER.parent
    report = home/'reports/report.html'
    settings = configuration(home)
    db = local_path(settings.get('db', core.DEFAULT_DB)) if local_source_enabled(settings) else None
    try:
        payload = dashboard.render(core.DEFAULT_LEDGER, report, db=db, device_name=settings.get('device_name', '本机'), local_sessions=local_sessions)
    except (ValueError, OSError, sqlite3.Error) as exc:
        notice(f'本机会话读取失败：{exc}；累计历史仍保留。', 'warn')
        payload = dashboard.render(core.DEFAULT_LEDGER, report)
    count = payload['completeness']['messages']
    notice(f'报告已生成 · {count:,} 条累计记录', 'ok')
    notice(f'报告目录：{report.parent}（HTML / Markdown / 文档看板）')
    core.atomic_json(state_path(home, 'report-status.json'), dict(at=datetime.now().strftime('%m/%d %H:%M'), records=count,
        devices=len(payload.get('devices', [])), tokens=sum(r['tot'] for r in payload['rows']), failures=settings.get('last_failures', 0)))
    obsolete = report.parent/'total.snapshot.json'
    if obsolete.is_file() and not obsolete.is_symlink():
        try:
            core.read_snapshot(obsolete)
        except (ValueError, OSError):
            notice('旧报告快照无法确认格式，已保留 total.snapshot.json。', 'warn')
        else:
            try:
                obsolete.unlink()
            except OSError as exc:
                notice(f'最新报告已保存，旧报告快照暂未清理：{exc}', 'warn')
    should_open = settings.get('open_browser', True) if open_report is None else open_report
    if should_open:
        open_path(report)
    return payload


def export_csv(home):
    from .dashboard import render
    folder = Path(home)/'reports'
    render(Path(home)/'ledger.db', folder/'report.html', local_sessions=[], csv_only=True)
    notice(f'CSV 已导出：{folder}（total.csv / reference-costs.csv，按需更新）', 'ok')
