"""Dependency-free interactive entry point."""
from pathlib import Path
import json
import sqlite3
import socket
import sys

from . import core
from . import __version__, update
from .terminal import menu, notice, prompt, paint
from .interaction import (compression_enabled, configuration, custom_export_retention, discover, identity, local_source_enabled,
                          save_backup_compression, state, update_device_name, validate_source)
from .sync import import_snapshot
from .actions import show_report
from . import actions, safety, web_actions
from .paths import export_directory, local_path
from .workspace import state_path, organize_state, inbox, snapshot_files


def ask_path(label, default=None):
    notice(label)
    if default:
        notice(f"默认：{default}（回车使用）")
    value = prompt("路径：").strip()
    if not value and default is None:
        raise ValueError("路径不能为空")
    return local_path(value if value else default)


def import_device_name(data, config):
    """Modern snapshots own their provenance; only legacy data needs a label."""
    if data['version'] != 1:
        return None
    default = data.get('device_name') or data['device']
    notice('旧版快照没有逐条设备来源，以下名称仅用于标记这份旧快照的来源。')
    name = prompt(f'旧快照来源机器 [{default}]：').strip() or default
    config.setdefault('device_aliases', {})[data['device']] = name
    return name


def export_mode():
    notice('默认完整导出主台账已有用量、设备来源、会话标题、项目路径及更新时间。')
    notice('标题和路径含隐私，仅交给可信设备；不包含对话正文或密钥。')
    answer = prompt('回车/1：完整合并导出  2：仅用量（缺标题/项目）  0：取消：').strip()
    if answer in ('', '1'):
        return True
    if answer == '2':
        return False
    if answer == '0':
        return None
    raise ValueError('请选择 1、2 或 0')


def manual_export(home, device, config, destination, complete):
    if not destination:
        folder = export_directory(home, config, 'manual-exports')
        destination = folder if config.get('export_dir') else None
    return actions.export_snapshot(home, device, config['device_name'], destination or None, complete,
                                   compressed=compression_enabled(config, 'compress_exports'))


def merge_files(paths, home, config):
    """Preview a batch once; preserve failed inputs and external originals."""
    from .sync import accept
    ledger = core.DEFAULT_LEDGER
    totals = dict(added=0, updated=0, same=0, metadata_updated=0, failed=0)
    prepared = []
    notice('预览逐文件与当前台账比较，多份快照可能包含相同消息；最终以实际合并结果为准。')
    unique = {}
    for p in paths:
        unique.setdefault(Path(p).resolve(), Path(p))
    for source in unique.values():
        try:
            data = core.verified_snapshot(source)
            info = actions.preview(data, ledger)
            notice(f"{Path(source).name} · {info['device']} · {info['start']} — {info['end']}")
            notice(f"新增 {info['added']} · 更新 {info['updated']} · 重复/旧值 {info['same']} · 冲突 {info['conflicts']} · {'含标题/路径' if info['metadata'] else '无标题/路径'}")
            if info['conflicts']:
                raise ValueError('身份冲突，未写入；请核对源文件')
            prepared.append((source, data))
        except (ValueError, OSError, sqlite3.Error) as exc:
            totals['failed'] += 1
            notice(f'{source.name} 无法合并：{exc}；保留文件。', 'error')
    if not prepared or prompt(f'确认合并以上 {len(prepared)} 份快照？[y/N]：').strip().lower() != 'y':
        return totals
    safety.backup(home, 'import')
    for source, data in prepared:
        try:
            name = import_device_name(data, config)
            result = accept(home, source, data, ledger, name)
            for key in result:
                totals[key] += result[key]
            config['last_import'] = str(Path(source).resolve())
            core.atomic_json(home/'menu-config.json', config)
            names = sorted({d['name'] for ds in data.get('sources', {}).values() for d in ds})
            notice('设备来源：' + (', '.join(names) or name or '来源未知'))
            notice('已合并并清理本地收件箱文件；外部源文件保留。', 'ok')
        except (ValueError, OSError, sqlite3.Error) as exc:
            totals['failed'] += 1
            notice(f'{Path(source).name} 合并未完成：{exc}；保留文件，请修复后重试。', 'error')
    notice(f"合并结果：新增 {totals['added']} · 更新 {totals['updated']} · 会话信息补齐/更新 {totals['metadata_updated']} · 重复/旧值 {totals['same']} · 失败 {totals['failed']} · 主台账 {len(state(ledger)):,} 条")
    actions.price_imported_usage(home, totals)
    return totals


def setup_exchange(home, config):
    from .sync import configure_exchange
    notice(f'本机工作目录：{home}（独立台账，不与其他设备共用）')
    notice(f"快照交换目录：{config.get('exchange') or '未配置'}（各设备共用，由云盘传输）")
    value = prompt('交换目录：输入/拖入路径，? 选择目录，- 关闭，回车保留：').strip()
    if value == '-':
        configure_exchange(home, config, '')
        return
    if value == '?':
        paths = actions.choose_paths(directory=True)
        value = str(paths[0]) if paths else ''
    if value:
        configure_exchange(home, config, value)
        notice('默认仅交换用量和设备来源；标题/路径不会共享。')
        if prompt('对可信设备额外共享标题和项目路径？含隐私 [y/N]：').strip().lower() == 'y':
            config['sync_metadata'] = True
        else:
            config['sync_metadata'] = False


def refresh(config, device, home, interactive=True, open_report=None):
    """Compatibility entry point; only interactive input belongs to the menu."""
    from .automation import refresh as run_refresh
    def ask(kind, value):
        if kind == 'source':
            return ask_path('未找到数据库，请指定本机 OpenCode 数据库（不可用时仍同步其他设备）', value)
        return import_device_name(value, config)
    return run_refresh(config, device, home, request_input=ask if interactive else None,
                       open_report=False, local_export=True)


def main():
    from .locking import workspace_lock
    from .terminal import configure_output
    configure_output()
    try:
        from .maintenance import Scheduler
        with workspace_lock(core.DEFAULT_LEDGER.parent):
            scheduler = Scheduler()
            try:
                command = _main(scheduler)
            finally:
                scheduler.close()
        if command:
            import os
            import subprocess
            try:
                result = subprocess.run(command, check=False)
            except FileNotFoundError as exc:
                raise ValueError('未找到 OpenCode 命令。') from exc
            finally:
                if sys.stdout.isatty() and os.environ.get('TERM') != 'dumb':
                    sys.stdout.write('\x1b[0m\x1b[?25h\x1b[2J\x1b[H')
                    sys.stdout.flush()
            if result.returncode:
                raise ValueError(f'OpenCode 已退出，退出码 {result.returncode}。')
    except (ValueError, OSError) as exc:
        notice(str(exc), 'error')
        raise SystemExit(1)


def preferences(home, config):
    while True:
        notice(f"[1] 启动检查更新：{'开' if config.get('check_updates', True) else '关'}")
        notice(f"[2] 默认快照导出目录：{config.get('export_dir') or '工作目录默认位置'}")
        compressed = compression_enabled(config, 'compress_exports')
        notice(f"[3] 压缩本地导出（gzip）：{'开' if compressed else '关'}")
        retain = custom_export_retention(config)
        notice(f"[4] 自定义目录仅保留本设备最新自动快照：{'开' if retain else '关'}")
        notice('[0] 返回')
        choice = prompt('选择要修改的项目：').strip()
        if choice == '0':
            return
        candidate = dict(config)
        if choice == '1':
            candidate['check_updates'] = not config.get('check_updates', True)
        elif choice == '2':
            value = prompt('已有目录路径（- 恢复默认，回车保留）：').strip()
            if value == '-':
                candidate.pop('export_dir', None)
                candidate.pop('keep_latest_custom_export', None)
            elif value:
                try:
                    folder = export_directory(home, dict(config, export_dir=value))
                except (ValueError, OSError) as exc:
                    notice(str(exc), 'warn')
                    continue
                if str(folder) != config.get('export_dir'):
                    candidate.pop('keep_latest_custom_export', None)
                candidate['export_dir'] = str(folder)
            else:
                continue
        elif choice == '3':
            candidate['compress_exports'] = not compressed
        elif choice == '4':
            if not config.get('export_dir'):
                notice('请先设置自定义导出目录。', 'warn')
                continue
            if not retain and prompt('下次刷新时清理当前目录中有本机回执的旧自动快照？[y/N]：').strip().lower() != 'y':
                continue
            candidate['keep_latest_custom_export'] = not retain
        else:
            notice('请选择 0–4。', 'warn')
            continue
        core.atomic_json(home/'menu-config.json', candidate)
        config.clear()
        config.update(candidate)


def _size_label(size):
    for unit, factor in (('GiB', 1024**3), ('MiB', 1024**2), ('KiB', 1024)):
        if size >= factor:
            return f'{size/factor:,.1f} {unit}'
    return f'{size:,} 字节'


def diagnostics(home, config):
    from .automation import diagnose, diagnostic_bundle
    from .sync import status as sync_status
    result = diagnose(home, config)
    labels = {'source': ('本机数据库', '在设置中检查数据库路径'),
              'pricing': ('价格设置', '核对价格文件、规则日期及汇率'),
              'ledger': ('历史台账', '检查磁盘或从有效备份恢复，不要删除台账'),
              'exchange': ('快照交换目录', '检查目录是否存在且可写')}
    for check in result['checks']:
        label, advice = labels[check['name']]
        status = '已跳过' if check.get('skipped') else '正常' if check['ok'] else '异常 · ' + advice
        notice(f'{label}：{status}', 'ok' if check['ok'] else 'warn')
    if not any(check['name'] == 'ledger' for check in result['checks']):
        notice('历史台账：尚未建立，首次刷新或导入后生成。')
    scale = result.get('scale') or {}
    if scale.get('ledger_bytes') is not None:
        notice(f"台账文件大小：{_size_label(scale['ledger_bytes'])}")
    if scale.get('ledger_free_bytes') is not None:
        notice(f"SQLite 空闲整页：{_size_label(scale['ledger_free_bytes'])}（可供台账重用，不代表可回收空间总量）。")
    backup = []
    if scale.get('backup_count') is not None:
        backup.append(f"{scale['backup_count']:,} 份")
    if scale.get('backup_bytes') is not None:
        backup.append(_size_label(scale['backup_bytes']))
    if backup:
        notice('台账备份：' + ' · '.join(backup))
    if not config.get('exchange'):
        notice('快照交换：未配置，可在设置中指定交换目录。')
    notice(f"交换范围：{'全部历史' if config.get('relay_history') else '本机来源'} · {'含标题/项目' if config.get('sync_metadata') else '仅用量'}")
    devices = sync_status(home)['devices']
    notice(f"已接收 {len(devices)} 台设备 · {sum(bool(d.get('stale')) for d in devices.values())} 台超过 24 小时未检查/无新快照")
    if prompt('导出脱敏诊断文件？[y/N]：').strip().lower() == 'y':
        notice(f'诊断文件：{diagnostic_bundle(home, config)}；分享前请检查。')


def settings_action(home, config, device, setting):
    """Keep settings errors local; return True only when a restart is needed."""
    config_path = home/'menu-config.json'
    while True:
        before = json.loads(json.dumps(config))
        try:
            if setting == '0':
                return False
            if setting == '1':
                notice(f"当前设备：{config['device_name']}")
                name = prompt('新名称（回车保留）：').strip()
                if name:
                    update_device_name(core.DEFAULT_LEDGER, config, device, name)
                    notice('设备名已修改；刷新后更新报告。', 'ok')
            elif setting == '2':
                from .workspace import migrate
                notice(f'当前目录：{home}')
                notice('请关闭其他 OCU 进程；每台设备使用独立目录。', 'warn')
                destination = ask_path('新工作目录（必须尚不存在）')
                if prompt('复制校验后切换，旧目录保留，继续？[y/N]：').strip().lower() == 'y':
                    safety.backup(home, 'migration')
                    target = migrate(home, destination)
                    notice(f'已切换：{target}；旧目录保留，请重新运行 ocu。', 'ok')
                    return True
            elif setting == '4':
                status = update.check(force=True)
                notice(status)
                if status in update.NO_UPGRADE:
                    return False
                if prompt('只更新程序，不清理工作目录；台账按原策略备份。继续？[y/N]：').strip().lower() == 'y':
                    return update.install(home)
            elif setting == '5':
                default = config.get('db', core.DEFAULT_DB) if local_source_enabled(config) else None
                db = ask_path('本机 OpenCode 数据库', default)
                config['db'] = str(validate_source(db, schema=False))
            elif setting == '7':
                compressed = compression_enabled(config, 'compress_backups')
                files = safety.backups(home)
                notice(f"自动备份 {len(files)} 份 · {_size_label(sum(p.stat().st_size for p in files))} · 保留最近 {config.get('backup_keep', 5)} 份")
                notice('换机请另存：ledger.db、当前价格文件（含旧价格文件）及 report-settings.json（如存在）。')
                notice('自动备份不含价格和报表配置；共享价格文件可能在工作目录外。新设备请建立独立身份。')
                notice(f"[z] 压缩新台账备份：{'开（.db.gz）' if compressed else '关（.db）'}")
                notice('仅影响新备份，不压缩 ledger.db，也不转换已有 .db 备份；两种格式合计按保留份数轮换。')
                notice('无论开关状态，新版 OCU 都可列出并恢复 .db 和 .db.gz；旧版 OCU 无法恢复压缩备份。', 'warn')
                operation = prompt('[b] 备份  [r] 恢复  [k] 保留份数  [z] 切换压缩  [0] 返回：').strip()
                if operation == 'z':
                    save_backup_compression(home, config, not compressed)
                    notice(f"压缩新台账备份已{'关闭' if compressed else '开启'}。", 'ok')
                    return False
                if operation == 'k':
                    value = prompt('保留份数 1–50（回车保留）：').strip()
                    if value:
                        if not value.isdigit() or not 1 <= int(value) <= 50:
                            raise ValueError('请输入 1–50，原设置不变')
                        config['backup_keep'] = int(value)
                if operation == 'b':
                    notice(f"备份：{safety.backup(home, 'manual') or '暂无台账'}")
                elif operation == 'r':
                    for i, file in enumerate(files, 1):
                        notice(f'[{i}] {file.name}')
                    number = prompt('备份编号（回车返回）：').strip()
                    if number.isdigit() and 1 <= int(number) <= len(files):
                        if prompt('恢复会回退累计记录，保留当前配置；先备份现状。输入 RESTORE 确认：') == 'RESTORE':
                            safety.restore(home, files[int(number)-1])
                            config.pop('processed_snapshots', None)
                            core.atomic_json(state_path(home, 'sync-state.json'), {'devices': {}})
                            show_report(device)
                            notice('已恢复台账；刷新可能重新补回源库和快照记录。', 'ok')
            elif setting == '8':
                diagnostics(home, config)
            else:
                raise ValueError('未知设置操作')
            if config != before:
                core.atomic_json(config_path, config)
            return False
        except (ValueError, OSError, sqlite3.Error) as exc:
            notice(f'设置未完成：{exc}；可修正后重试。', 'error')
            return False


def report_preferences(home):
    from .reporting import settings, validate
    path = home/'report-settings.json'
    while True:
        current = settings(home)
        notice(f"[1] 时区  {current['label']}\n[2] 汇率  {current['usd_to_cny']:g} CNY/USD\n[3] 价格配置文件\n[0] 返回")
        choice = prompt('选择项目：').strip()
        if choice == '0':
            return
        try:
            if choice == '3':
                if not path.exists():
                    core.atomic_json(path, {k: v for k, v in current.items() if k not in ('tz', 'label')})
                notice(f'价格配置：{path}；修改前请备份，保存后刷新生效。')
                actions.open_directory(home)
                continue
            if choice not in ('1', '2'):
                notice('请选择 0–3。', 'warn')
                continue
            key = 'timezone_offset' if choice == '1' else 'usd_to_cny'
            value = prompt('UTC 时差 -12 至 14：' if choice == '1' else '美元兑人民币汇率：').strip()
            if not value:
                continue
            candidate = {k: v for k, v in current.items() if k not in ('tz', 'label')}
            candidate[key] = float(value)
            validate(candidate)
            if candidate[key] != current[key]:
                core.atomic_json(path, candidate)
                notice('已保存，刷新后生效。', 'ok')
        except (ValueError, OSError) as exc:
            notice(f'未修改：{exc}', 'warn')


def sync_preferences(home, config):
    while True:
        notice(f"交换目录：{config.get('exchange') or '未配置'}")
        notice(f"共享范围：{'全部历史' if config.get('relay_history') else '本机来源'} · {'含标题/项目' if config.get('sync_metadata') else '仅用量'}")
        notice(f"价格同步文件：{config.get('price_sync_file') or '未配置'}")
        notice(f"直接使用价格文件：{config.get('active_price_file') or '工作目录默认文件'}")
        notice(f"价格同步模式：{ {'append': '追加（冲突时停止）', 'overwrite': '覆盖同键', 'replace': '整体替换'} .get(config.get('price_sync_mode', 'append'), '无效')}")
        notice('[1] 交换目录\n[2] 共享标题与项目\n[3] 转发全部历史\n[4] 价格同步文件\n[5] 价格同步模式\n[6] 直接使用价格文件')
        notice(f"[7] 压缩交换快照（gzip）：{'开' if config.get('compress_snapshots') else '关'}（仅影响本机发布）\n[0] 返回")
        choice = prompt('选择项目：').strip()
        if choice == '0':
            return
        before = dict(config)
        try:
            if choice == '1':
                setup_exchange(home, config)
            elif choice in ('2', '3'):
                if not config.get('exchange'):
                    notice('请先配置交换目录。', 'warn')
                    continue
                key = 'sync_metadata' if choice == '2' else 'relay_history'
                if key == 'sync_metadata' and not config.get(key):
                    if prompt('共享标题和项目路径含隐私，仅用于可信设备，开启？[y/N]：').strip().lower() != 'y':
                        continue
                config[key] = not config.get(key, False)
            elif choice == '4':
                value = prompt('价格同步文件路径（- 关闭，回车保留）：').strip()
                if value == '-':
                    config.pop('price_sync_file', None)
                elif value:
                    if config.get('active_price_file'):
                        raise ValueError('请先恢复本地价格文件，再启用旧版价格同步。')
                    from .prices import sync_file
                    path = local_path(value)
                    sync_file(home, path, config.get('price_sync_mode', 'append'))
                    config['price_sync_file'] = str(path.resolve())
            elif choice == '5':
                mode = prompt('1 追加  2 覆盖同键  3 整体替换  0 返回：').strip()
                if mode == '1':
                    config['price_sync_mode'] = 'append'
                elif mode == '2':
                    if prompt('覆盖本地同键价格，先备份，确认？[y/N]：').strip().lower() == 'y':
                        config['price_sync_mode'] = 'overwrite'
                elif mode == '3':
                    if prompt('整体替换本地价格，移除同步文件中没有的规则，先备份，确认？[y/N]：').strip().lower() == 'y':
                        config['price_sync_mode'] = 'replace'
                elif mode != '0':
                    raise ValueError('请选择 0–3')
            elif choice == '6':
                value = prompt('已有价格文件路径（- 恢复本地，回车保留）：').strip()
                if value == '-':
                    if config.get('active_price_file'):
                        from .prices import sync_file
                        try:
                            sync_file(home, config['active_price_file'], 'append')
                        except (ValueError, OSError) as exc:
                            notice(f'无法合并共享价格：{exc}；本地价格可能过期。', 'warn')
                            if '价格规则冲突' in str(exc):
                                if prompt('备份本地并使用共享同键价格？输入 MERGE 确认：').strip() != 'MERGE':
                                    continue
                                sync_file(home, config['active_price_file'], 'overwrite')
                            elif prompt('仍使用本地价格？输入 LOCAL 确认：').strip() != 'LOCAL':
                                continue
                    config.pop('active_price_file', None)
                elif value:
                    from .prices import sync_file
                    path = local_path(value)
                    if config.get('active_price_file') and local_path(config['active_price_file']).resolve() == path.resolve():
                        if not path.is_file():
                            raise ValueError(f'价格文件不可用：{path}')
                        continue
                    if config.get('active_price_file') and local_path(config['active_price_file']).resolve() != path.resolve():
                        sync_file(home, config['active_price_file'], 'append')
                    sync_file(home, path, 'append')
                    config['active_price_file'] = str(path.resolve())
                    config.pop('price_sync_file', None)
            elif choice == '7':
                enable = not config.get('compress_snapshots', False)
                if enable and prompt('旧版 OCU 只接收普通 JSON。所有接收端都支持 gzip，确认开启压缩发布？[y/N]：').strip().lower() != 'y':
                    continue
                config['compress_snapshots'] = enable
            else:
                notice('请选择 0–7。', 'warn')
            if config != before:
                core.atomic_json(home/'menu-config.json', config)
        except (ValueError, OSError) as exc:
            notice(f'同步设置未完成：{exc}', 'error')


def advanced_settings(home, config, device):
    while True:
        notice('高级\n[1] 数据源\n[2] 迁移目录\n[3] 备份与恢复\n[4] 诊断\n[0] 返回')
        choice = prompt('选择项目：').strip()
        if choice == '0':
            return False
        action = {'1': '5', '2': '2', '3': '7', '4': '8'}.get(choice)
        if action and settings_action(home, config, device, action):
            return True
        if not action:
            notice('请选择 0–4。', 'warn')


def settings_menu(home, config, device):
    while True:
        notice(f"设置\n[1] 设备名称  {config['device_name']}\n[2] 偏好\n[3] 报表\n[4] 更新\n[5] 高级\n[0] 返回")
        choice = prompt('选择项目：').strip()
        try:
            if choice == '0':
                return False
            if choice == '2':
                preferences(home, config)
            elif choice == '3':
                report_preferences(home)
            elif choice == '5':
                if advanced_settings(home, config, device):
                    return True
            elif choice in ('1', '4'):
                if settings_action(home, config, device, choice):
                    return True
            else:
                notice('请选择 0–5。', 'warn')
        except (ValueError, OSError, sqlite3.Error) as exc:
            notice(f'设置未完成：{exc}；可修正后重试。', 'error')


def session_menu():
    from . import sessions
    notice('会话来自当前 OpenCode 服务，可能与 OCU 配置的数据源不同。')
    while True:
        items = sessions.list_sessions()
        if not items:
            notice('本机 OpenCode 服务中没有会话。')
            return
        lines = ['  ' + line for line in sessions.table(items)]
        lines.extend(['  时间为本机时区；累计 token 包含输入、输出、推理及缓存。',
                      '  [o] 进入会话  [r] 重命名  [d] 编号删除  [b] 框选删除  [0] 返回'])
        sys.stdout.write('\n'.join(paint(line, '0') for line in lines) + '\n')
        sys.stdout.flush()
        choice = prompt('选择操作：').strip().lower()
        if choice == '0':
            return
        if choice not in ('o', 'r', 'd', 'b'):
            notice('请选择 o、r、d、b 或 0。', 'warn')
            continue
        if choice == 'b':
            indices = sessions.choose_checkboxes(items)
            if indices is None:
                notice('当前终端不支持框选，请改用编号输入。', 'warn')
                continue
            if not indices:
                notice('未选择会话。')
                continue
            selected = {items[i]['id'] for i in indices}
        else:
            label = '输入一个会话编号（回车取消）：' if choice in ('o', 'r') else '输入会话编号（例：2-3,5,7-9；回车取消）：'
            value = prompt(label).strip()
            if not value:
                continue
            try:
                if choice in ('o', 'r') and (not value.isascii() or not value.isdigit()):
                    raise ValueError('请选择一个会话')
                indices = sessions.parse_selection(value, len(items))
            except ValueError:
                notice('编号无效，未执行操作。', 'warn')
                continue
            selected = {items[i]['id'] for i in indices}
        if choice == 'o':
            if len(selected) != 1:
                notice('进入会话请选择一个编号。', 'warn')
                continue
            command = sessions.session_command(next(item for item in items if item['id'] in selected))
            notice('退出 OCU 并进入 OpenCode；退出会话后返回终端。')
            return command
        if choice == 'r':
            if len(selected) != 1:
                notice('重命名请选择一个会话。', 'warn')
                continue
            title = prompt('新标题（回车取消）：').strip()
            if title:
                sessions.local_service()
                sessions.api('patch', sessions.path(next(iter(selected))), {'title': title})
                notice('会话已重命名；刷新报告后更新看板。', 'ok')
            continue
        affected = sessions.descendants(items, selected)
        if affected & sessions.active_ids():
            notice('所选会话或其子会话正在运行，未执行删除。', 'warn')
            continue
        notice('将从 OpenCode 删除以下会话及其对话；OCU 已采集的用量保留：', 'warn')
        for item in items:
            if item['id'] in affected:
                notice(f"{item.get('title') or '未命名会话'} · {item['id']}")
        if prompt(f'共 {len(affected)} 个会话，输入 DELETE 确认：').strip() != 'DELETE':
            notice('已取消。')
            continue
        from .report_server import delete_sessions
        try:
            delete_sessions(selected, affected, on_delete=lambda sid: notice(f'已删除 {sid} 及其子会话。', 'ok'))
        except ValueError as exc:
            notice(f'删除未确认：{exc}；请重新查看列表。', 'warn')
        notice('刷新报告后更新看板；已采集的历史用量保留。')


def price_entry(home, device):
    """Prompt for one explicit, validated model price; never infer free rates."""
    from . import prices
    from .reference_costs import refresh as refresh_costs
    from .reporting import report_settings, validate
    from .workspace import active_price_path
    notice(f"模型价格文件：{active_price_path(home)}")
    groups = prices.missing_models(home)
    if not groups:
        notice('没有待补价记录；若尚未刷新，请先刷新台账。')
        return
    labels = {'input': '输入', 'output': '输出', 'reasoning': '推理', 'cache_read': '缓存读', 'cache_write': '缓存写'}
    for i, group in enumerate(groups, 1):
        fields = '、'.join(labels[k] for k in core.COUNTS if k in group['fields'])
        notice(f"[{i}] {group['provider']} / {group['model']} · {group['messages']:,} 条 · {group['tokens']:,} token · {group['first']} 至 {group['last']} · 涉及 {fields}")
    value = prompt('选择缺价模型编号，0 返回：').strip()
    if value in ('', '0'):
        return
    if not value.isdigit() or not 1 <= int(value) <= len(groups):
        raise ValueError('模型编号无效')
    group = groups[int(value)-1]
    mode = prompt('输入价格 [1]，标记该模型免费 [2]，0 返回：').strip()
    if mode in ('', '0'):
        return
    if mode not in ('1', '2'):
        raise ValueError('选项无效')
    currency = 'CNY'
    rates = {}
    if mode == '1':
        currency = (prompt('币种 CNY 或 USD [CNY]：').strip() or 'CNY').upper()
        for key in core.COUNTS:
            value = prompt(f'{labels[key]}单价（每百万 token；留空表示未知）：').strip()
            if value:
                rates[key] = float(value)
    else:
        if prompt('确认该模型所有 token 类别均免费？[y/N]：').strip().lower() != 'y':
            return
        rates = {key: 0 for key in core.COUNTS}
    effective = prompt(f"生效日期 YYYY-MM-DD，回车覆盖所有尚未定价历史 [{group['first']}]：").strip() or group['first']
    source = prompt('价格来源或备注（可留空）：').strip() or ('用户确认免费' if mode == '2' else '用户手动输入')
    from datetime import datetime, timezone
    rule = dict(provider=group['provider'], model=group['model'], effective_from=effective,
                currency=currency, source=source, updated_at=datetime.now(timezone.utc).isoformat(), **rates)
    current = report_settings(home)
    validate(dict(current, prices=[*current['prices'], rule]))
    count = prices.preview_rule(home, rule)
    from .pricing.engine import price_providers
    channels = price_providers(rule['provider'])
    if len(channels) > 1:
        notice('、'.join(channels) + ' 共用此价格。')
    notice(f'价格预览：{rule}；预计补算 {count} 条。已保存的参考费用不会改变；历史回算仅为估算。')
    if prompt('确认保存并补算？[y/N]：').strip().lower() != 'y':
        return
    prices.save_rule(home, rule)
    before = sum(g['messages'] for g in prices.missing_models(home))
    refresh_costs(Path(home)/'ledger.db', home)
    after = sum(g['messages'] for g in prices.missing_models(home))
    notice(f'价格已保存；补算 {before-after} 条，仍有 {after} 条缺价。', 'ok')
    if show_report(device, open_report=False) is None:
        notice('价格已保存，但报告更新失败；可稍后刷新。', 'warn')


def data_menu(home, config, device):
    """Occasional data operations, separate from everyday report viewing."""
    while True:
        notice('数据')
        for label in ('[1] 导入', '[2] 同步设置',
                      '[3] 导出 CSV', '[4] 打开目录', '[5] 模型参考价格', '[6] 导出快照', '[0] 返回'):
            notice(label)
        pending = snapshot_files(inbox(home))
        if pending:
            notice(f'[r] 重试 {len(pending)} 份待处理导入')
        choice = prompt('选择操作：').strip().lower()
        try:
            if choice == '0':
                return
            if choice in ('1', 'r'):
                if choice == 'r':
                    sources = pending
                else:
                    value = prompt('输入/拖入快照路径，? 选择文件，0 返回：').strip()
                    if value in ('', '0'):
                        continue
                    sources = actions.choose_paths() if value == '?' else [local_path(value)]
                if sources:
                    result = merge_files(sources, home, config)
                    if any(result[k] for k in ('added', 'updated', 'metadata_updated')):
                        show_report(device, open_report=False)
            elif choice == '2':
                sync_preferences(home, config)
            elif choice == '3':
                actions.export_csv(home)
            elif choice == '4':
                notice(f'工作目录：{home}')
                actions.open_directory(home)
            elif choice == '5':
                from .prices import overview
                import shutil
                width = max(20, shutil.get_terminal_size((80, 24)).columns - 4)
                for line in overview(home, device, width=width):
                    print(paint('  ' + line, '0'))
                if prompt('[p] 补充缺价模型价格，回车返回数据菜单：').strip().lower() == 'p':
                    price_entry(home, device)
            elif choice == '6':
                complete = export_mode()
                if complete is not None:
                    notice(f"默认导出目录：{config.get('export_dir') or home/'manual-exports'}")
                    compressed = compression_enabled(config, 'compress_exports')
                    notice(f"导出到目录时使用{'压缩 JSON（.json.gz）' if compressed else '普通 JSON'}；指定文件时以 .json 或 .json.gz 后缀为准。")
                    value = prompt('导出文件路径或已有目录（回车使用默认目录）：').strip()
                    dest = manual_export(home, device, config, value, complete)
                    notice(actions.export_summary(dest, complete))
                    notice(f'快照已导出：{dest}', 'ok')
            else:
                notice('请选择 0–6，待处理导入可选 r。', 'warn')
        except (ValueError, OSError, sqlite3.Error) as exc:
            notice(f'操作未完成：{exc}；已保存历史保留。', 'error')


def _main(scheduler=None):
    home = core.DEFAULT_LEDGER.parent
    config_path = home / "menu-config.json"
    try:
        config = configuration(home)
        try:
            device = identity(config, home, lambda text: prompt(text).strip().lower() == 'y')
        except ValueError as exc:
            notice(str(exc), 'warn')
            notice('不会接管原目录；可创建本机独立工作目录，重启后再导入其他设备快照。')
            if prompt('创建本机默认目录？[y/N]：').strip().lower() == 'y':
                from .workspace import pointer
                target = Path.home()/'.local/share'/f'ocusage-{socket.gethostname()}'
                if target.exists():
                    raise ValueError('建议目录已存在，请手动选择独立路径，未覆盖')
                target.mkdir(parents=True)
                core.atomic_json(pointer(), {'workspace': str(target)})
                notice(f'已创建 {target}，请重新启动 ocu。', 'ok')
            return
        config["device"] = device
        organize_state(home)
        update.previous_result(home)
        if config.get('check_updates', True):
            notice('正在检查版本…')
        status = update.check() if config.get('check_updates', True) else ''
        if status in (update.UP_TO_DATE, update.AHEAD):
            status = ''
        if not config.get("device_name"):
            notice('首次设置：本机独立保存台账，多设备只交换快照；可随时在设置中修改。')
            config["device_name"] = prompt(f"机器名称 [{socket.gethostname()}]：").strip() or socket.gethostname()
            if sys.stdin.isatty():
                try:
                    found = discover(config)
                    if found:
                        notice(f'发现数据库：{found}')
                        choice = prompt('回车使用此数据库，输入其他数据库路径，或 n 暂不采集：').strip()
                        if choice.lower() in ('', 'y', 'yes'):
                            config['db'] = str(found)
                        else:
                            config.pop('db', None)
                            config['auto_discover_db'] = False
                            if choice.lower() in ('n', 'no'):
                                notice('已跳过本机采集。可导入快照，或在 设置 → 高级 → 数据源 选择数据库。')
                            else:
                                config['db'] = str(validate_source(choice, schema=False))
                    else:
                        notice('暂未发现数据库，首次刷新时可指定；也可只导入其他设备快照。', 'warn')
                except (ValueError, OSError, sqlite3.Error) as exc:
                    notice(f'数据源未设置成功：{exc}；可在 设置 → 高级 → 数据源 重新选择。', 'warn')
                notice(f"设备：{config['device_name']} · 工作目录：{home} · 交换：{config.get('exchange') or '未启用（数据 → 同步设置）'}")
            core.atomic_json(config_path, config)
        home.mkdir(parents=True, exist_ok=True)
        from .reporting import initialize_prices
        initialize_prices(home)
        import threading
        operation_lock = threading.Lock()
        restart_required = threading.Event()
        def refresh_from_browser():
            if not operation_lock.acquire(blocking=False):
                raise ValueError('OCU 正在执行其他操作，请稍后再试。')
            try:
                if restart_required.is_set():
                    raise ValueError('请退出并重新运行 OCU。')
                return refresh(config, device, home, interactive=False)
            finally:
                operation_lock.release()
        def session_from_browser(action, data):
            from . import sessions, report_server
            if not operation_lock.acquire(blocking=False):
                raise ValueError('OCU 正在执行其他操作，请稍后再试。')
            try:
                if restart_required.is_set():
                    raise ValueError('请退出并重新运行 OCU。')
                return sessions.list_sessions() if action == 'list' else report_server.perform(action, data)
            finally:
                operation_lock.release()
        browser_settings = web_actions.BrowserSettingsContext(
            home=home,
            config=config,
            device=device,
            operation_lock=operation_lock,
            restart_required=restart_required,
            manual_export=manual_export,
            validate_source=validate_source,
            update_device_name=update_device_name,
        )
        def settings_from_browser(action, data):
            return web_actions.settings_from_browser(browser_settings, action, data)
        if scheduler:
            scheduler.start(home, config, refresh_from_browser)
        while True:
            summary = actions.summary(home)
            pending = len(snapshot_files(inbox(home)))
            if pending:
                summary += f'\n待重试导入 {pending} 份 · 数据 → r'
            menu(__version__, config["device_name"], home.resolve(), '\n'.join(v for v in (status, summary) if v))
            choice = prompt("选择操作：").strip().lower()
            if restart_required.is_set() and choice != '0':
                notice('更新或迁移已完成，请选择 0 退出并重新运行 OCU。', 'warn')
                continue
            if choice in ('5', 'h', '?'):
                from .help import show
                show(home)
                continue
            if choice == '4':
                with operation_lock:
                    if restart_required.is_set():
                        notice('请退出并重新运行 OCU。', 'warn')
                        continue
                    if settings_menu(home, config, device):
                        return
                continue
            if choice == "0":
                with operation_lock:
                    pass
                return
            try:
                with operation_lock:
                    if restart_required.is_set():
                        notice('请退出并重新运行 OCU。', 'warn')
                        continue
                    if choice == "1":
                        refresh(config, device, home)
                    elif choice == 'v':
                        actions.view_report(home, refresh=refresh_from_browser, settings=settings_from_browser, active=lambda: not restart_required.is_set(), session_action=session_from_browser)
                    elif choice == 't':
                        actions.view_textboard(home)
                    elif choice == 'd':
                        actions.open_directory(home/'reports')
                    elif choice == "2":
                        data_menu(home, config, device)
                    elif choice == '3':
                        command = session_menu()
                        if command:
                            restart_required.set()  # Browser actions must not outlive the workspace lock.
                            return command
                    else:
                        notice("请选择 0–4、v、t 或 ?。", "warn")
            except (ValueError, OSError, sqlite3.Error) as exc:
                notice(str(exc), "error")
                notice('已提交的历史仍保留；请检查上方失败步骤，可在设置中查看备份。', 'warn')
    except (EOFError, KeyboardInterrupt):
        notice("已退出。")
    except (ValueError, OSError, sqlite3.Error) as exc:
        notice(f"配置读取失败：{exc}", "error")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
