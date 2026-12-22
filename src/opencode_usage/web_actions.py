"""Browser settings operations with explicit menu-owned dependencies."""
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any, Callable

from . import actions, core, safety, update
from .interaction import compression_enabled, custom_export_retention, save_backup_compression
from .paths import export_directory, local_path
from .workspace import state_path


@dataclass
class BrowserSettingsContext:
    """State and callbacks needed by the interactive report settings bridge."""

    home: Path
    config: dict
    device: str
    operation_lock: Any
    restart_required: Any
    manual_export: Callable[..., Any]
    validate_source: Callable[..., Any]
    update_device_name: Callable[..., Any]


def settings_from_browser(context, action, data):
    """Dispatch one browser settings action without importing the menu loop."""
    from .reporting import settings as report_settings, validate

    home, config, device = context.home, context.config, context.device
    if not context.operation_lock.acquire(blocking=False):
        raise ValueError('OCU 正在执行其他操作，请稍后再试。')
    try:
        if context.restart_required.is_set():
            raise ValueError('请退出并重新运行 OCU。')
        if action == 'install-update':
            if data.get('confirm') is not True:
                raise ValueError('更新需要确认。')
            if 'mode' in data:
                raise ValueError('此看板使用旧版更新选项。请刷新报告，或在终端选择 设置 → 更新；不会清理工作目录。')
            status = update.check(force=True)
            if status in update.NO_UPGRADE:
                return {'message': status}
            if not update.install(home):
                raise ValueError('更新未完成，请检查终端输出。')
            context.restart_required.set()
            return {'message': '程序更新已完成或准备就绪。请在终端退出 OCU 后重新运行。'}
        if action == 'migrate-workspace':
            from .workspace import migrate
            destination = data.get('path')
            if data.get('confirm') is not True or not isinstance(destination, str) or not destination.strip():
                raise ValueError('请输入新工作目录并确认迁移。')
            safety.backup(home, 'migration')
            target = migrate(home, local_path(destination.strip()))
            context.restart_required.set()
            return {'message': f'已切换至 {target}，旧目录保留。请在终端退出 OCU 后重新运行。'}
        if action == 'open-workspace':
            if not actions.open_directory(home):
                raise ValueError('无法打开工作目录。')
            return {'message': '已打开工作目录。'}
        if action == 'export-csv':
            actions.export_csv(home)
            return {'message': f'CSV 已导出至 {home / "reports"}。'}
        if action == 'export-snapshot':
            path, metadata = data.get('path'), data.get('include_metadata')
            if not isinstance(path, str) or type(metadata) is not bool:
                raise ValueError('导出路径或选项无效。')
            dest = context.manual_export(home, device, config, path.strip(), metadata)
            return {'message': f'快照已导出：{dest}。' + actions.export_summary(dest, metadata)}
        if action == 'export-dir-save':
            value = data.get('path')
            compress = compression_enabled(data if 'compress_exports' in data else config, 'compress_exports')
            if not isinstance(value, str):
                raise ValueError('导出目录无效。')
            candidate = dict(config, compress_exports=compress)
            if value.strip():
                folder = export_directory(home, dict(config, export_dir=value.strip()))
                candidate['export_dir'] = str(folder)
            else:
                candidate.pop('export_dir', None)
            # Older dashboards omit the flag. Never transfer their old opt-in to a new path.
            if candidate.get('export_dir') != config.get('export_dir'):
                candidate.pop('keep_latest_custom_export', None)
            if 'keep_latest_custom_export' in data:
                enabled = custom_export_retention(data)
                if enabled and not candidate.get('export_dir'):
                    raise ValueError('请先设置自定义导出目录。')
                candidate['keep_latest_custom_export'] = enabled
            core.atomic_json(home/'menu-config.json', candidate)
            config.clear()
            config.update(candidate)
            return {'message': '本地快照导出设置已保存。'}
        if action in ('prices-get', 'prices-preview', 'prices-save'):
            from . import prices
            from .workspace import active_price_path
            from .reporting import report_settings as pricing_settings, validate as validate_prices
            if action == 'prices-get':
                groups = prices.missing_models(home)
                for group in groups:
                    group['fields'] = sorted(group['fields'])
                path = active_price_path(home)
                rules = json.loads(path.read_text(encoding='utf-8')) if path.exists() else []
                return {'path': str(path.resolve()), 'missing': groups, 'rules': rules}
            rule = data.get('rule')
            if not isinstance(rule, dict) or any(not isinstance(rule.get(k), str) or not rule[k].strip() for k in ('provider', 'model', 'effective_from', 'currency')):
                raise ValueError('请输入供应商、模型、日期和币种。')
            allowed = {'provider', 'model', 'effective_from', 'currency', 'source', *core.COUNTS}
            if set(rule) - allowed or ('source' in rule and not isinstance(rule['source'], str)):
                raise ValueError('价格规则包含无效字段。')
            current = pricing_settings(home)
            validate_prices(dict(current, prices=[*current['prices'], rule]))
            count = prices.preview_rule(home, rule)
            if action == 'prices-preview':
                return {'count': count}
            if data.get('confirm') is not True:
                raise ValueError('保存价格需要确认。')
            from datetime import datetime, timezone
            rule = dict(rule, updated_at=datetime.now(timezone.utc).isoformat())
            prices.save_rule(home, rule)
            before = sum(g['messages'] for g in prices.missing_models(home))
            from .reference_costs import refresh as refresh_costs
            refresh_costs(core.DEFAULT_LEDGER, home)
            after = sum(g['messages'] for g in prices.missing_models(home))
            rendered = actions.show_report(device, open_report=False)
            return {'message': f'价格已保存；补算 {before-after} 条，仍有 {after} 条缺价。' + ('报告已更新，请刷新页面。' if rendered is not None else '报告更新失败，请稍后刷新。')}
        if action == 'backup-settings-save':
            save_backup_compression(home, config, data.get('compress_backups'))
            return {'message': '台账备份设置已保存。'}
        if action == 'backup-create':
            from .safety import backup
            path = backup(home, 'manual')
            return {'message': f'备份已保存：{path}' if path else '暂无台账可备份。'}
        if action == 'backup-list':
            from .safety import backups
            return {'backups': [p.name for p in backups(home)]}
        if action == 'backup-restore':
            from .safety import backups, restore
            name = data.get('name')
            if data.get('confirm') != 'RESTORE' or not isinstance(name, str):
                raise ValueError('恢复需要输入 RESTORE 确认。')
            selected = next((p for p in backups(home) if p.name == name), None)
            if selected is None:
                raise ValueError('备份不存在，请重新选择。')
            restore(home, selected)
            config.pop('processed_snapshots', None)
            core.atomic_json(state_path(home, 'sync-state.json'), {'devices': {}})
            if actions.show_report(device, open_report=False) is None:
                return {'message': '台账已恢复，但报告生成失败；请在终端检查。'}
            return {'message': '台账已恢复，刷新页面查看报告。'}
        if action == 'diagnose':
            from .automation import diagnose
            result = diagnose(home, config)
            labels = {'source': '本机数据库', 'ledger': '历史台账', 'exchange': '交换目录'}
            return {'message': '；'.join(f"{labels.get(c['name'], c['name'])}：{'已跳过' if c.get('skipped') else '正常' if c['ok'] else '异常'}" for c in result['checks'])}
        if action == 'device-save':
            context.update_device_name(core.DEFAULT_LEDGER, config, device, data.get('name'))
            core.atomic_json(home/'menu-config.json', config)
            return {'message': '设备名称已保存，刷新报告后生效。'}
        if action == 'source-save':
            value = data.get('path')
            if not isinstance(value, str) or not value.strip():
                raise ValueError('请输入数据库路径。')
            config['db'] = str(context.validate_source(value.strip()))
            core.atomic_json(home/'menu-config.json', config)
            return {'message': '数据源已保存，刷新报告后生效。'}
        if action in ('import-preview', 'import-confirm'):
            value = data.get('path')
            if not isinstance(value, str) or not value.strip():
                raise ValueError('请输入快照路径。')
            source = local_path(value.strip())
            snapshot = core.read_snapshot(source)
            info = actions.preview(snapshot, core.DEFAULT_LEDGER)
            digest = core.content_hash(snapshot)
            if info['conflicts']:
                raise ValueError('快照存在身份冲突，未写入。')
            if action == 'import-preview':
                return {'preview': info, 'digest': digest, 'legacy': snapshot['version'] == 1}
            if data.get('digest') != digest:
                raise ValueError('快照已变化，请重新预览。')
            alias = data.get('alias')
            if snapshot['version'] == 1:
                if not isinstance(alias, str) or not alias.strip() or len(alias) > 80:
                    raise ValueError('请输入旧版快照来源名称。')
                alias = alias.strip()
            else:
                alias = None
            from .sync import accept
            safety.backup(home, 'import')
            result = accept(home, source, snapshot, core.DEFAULT_LEDGER, alias)
            if alias:
                config.setdefault('device_aliases', {})[snapshot['device']] = alias
            config['last_import'] = str(source.resolve())
            core.atomic_json(home/'menu-config.json', config)
            actions.price_imported_usage(home, result)
            return {'message': f"导入完成：新增 {result['added']}，更新 {result['updated']}，重复 {result['same']}。请刷新报告。"}
        if action == 'sync-save':
            from .sync import configure_exchange
            exchange = data.get('exchange')
            metadata, relay = data.get('sync_metadata'), data.get('relay_history')
            price_file = data.get('price_sync_file', config.get('price_sync_file', ''))
            price_mode = data.get('price_sync_mode', config.get('price_sync_mode', 'append'))
            compress = data.get('compress_snapshots', config.get('compress_snapshots', False))
            if not isinstance(exchange, str) or type(metadata) is not bool or type(relay) is not bool:
                raise ValueError('同步设置无效。')
            if type(compress) is not bool:
                raise ValueError('交换快照压缩设置无效。')
            if not isinstance(price_file, str):
                raise ValueError('价格同步文件路径无效。')
            if price_file.strip() and config.get('active_price_file'):
                raise ValueError('请先恢复本地价格文件，再启用旧版价格同步。')
            if price_mode not in ('append', 'overwrite', 'replace'):
                raise ValueError('价格同步模式无效。')
            if price_mode in ('overwrite', 'replace') and data.get('confirm_price_overwrite') is not True:
                raise ValueError('覆盖价格规则需要确认。')
            if metadata and data.get('confirm_metadata') is not True:
                raise ValueError('共享标题和路径需要确认。')
            candidate = dict(config, sync_metadata=metadata, relay_history=relay,
                             compress_snapshots=compress, price_sync_mode=price_mode)
            configure_exchange(home, candidate, exchange.strip())
            if price_file.strip():
                from .prices import sync_file
                price_path = local_path(price_file.strip())
                candidate['price_sync_file'] = str(price_path.resolve())
                sync_file(home, price_path, price_mode)
            else:
                candidate.pop('price_sync_file', None)
            core.atomic_json(home/'menu-config.json', candidate)
            config.clear()
            config.update(candidate)
            return {'message': '同步设置已保存。'}
        if action == 'price-file-save':
            value = data.get('path')
            if not isinstance(value, str):
                raise ValueError('价格文件路径无效。')
            if value.strip():
                from .prices import sync_file
                path = local_path(value.strip())
                if config.get('active_price_file') and local_path(config['active_price_file']).resolve() == path.resolve():
                    if not path.is_file():
                        raise ValueError(f'价格文件不可用：{path}')
                    return {'message': '价格文件设置未改变。'}
                if config.get('active_price_file') and local_path(config['active_price_file']).resolve() != path.resolve():
                    sync_file(home, config['active_price_file'], 'append')
                sync_file(home, path, 'append')
                config['active_price_file'] = str(path.resolve())
                config.pop('price_sync_file', None)
            else:
                if config.get('active_price_file'):
                    from .prices import sync_file
                    try:
                        sync_file(home, config['active_price_file'], 'append')
                    except (ValueError, OSError) as exc:
                        if data.get('confirm_local') != 'LOCAL':
                            raise ValueError(f'无法合并共享价格：{exc}；本地价格可能过期，需确认切回。') from exc
                config.pop('active_price_file', None)
            core.atomic_json(home/'menu-config.json', config)
            return {'message': '价格文件设置已保存。'}
        current = report_settings(home)
        if action == 'settings-save':
            candidate = {k: v for k, v in current.items() if k not in ('tz', 'label')}
            for key in ('timezone_offset', 'usd_to_cny'):
                value = data.get(key)
                if type(value) not in (int, float):
                    raise ValueError('请输入有效的时区和汇率。')
                candidate[key] = value
            validate(candidate)
            check_updates = data.get('check_updates')
            if type(check_updates) is not bool:
                raise ValueError('更新检查设置无效。')
            core.atomic_json(home/'report-settings.json', candidate)
            config['check_updates'] = check_updates
            core.atomic_json(home/'menu-config.json', config)
            current = report_settings(home)
        from .workspace import price_path
        return {'timezone_offset': current['timezone_offset'], 'usd_to_cny': current['usd_to_cny'],
                'check_updates': config.get('check_updates', True), 'exchange': config.get('exchange', ''), 'price_sync_file': config.get('price_sync_file', ''), 'price_sync_mode': config.get('price_sync_mode', 'append'),
                'sync_metadata': config.get('sync_metadata', False), 'relay_history': config.get('relay_history', False),
                'compress_snapshots': config.get('compress_snapshots', False), 'compress_exports': compression_enabled(config, 'compress_exports'),
                'keep_latest_custom_export': custom_export_retention(config),
                'compress_backups': compression_enabled(config, 'compress_backups'),
                'device_name': config.get('device_name', ''), 'db': config.get('db', ''),
                'workspace': str(home.resolve()), 'price_path': config.get('active_price_file') or str(price_path(home, 'model-prices.json').resolve()), 'active_price_file': config.get('active_price_file', ''), 'export_dir': config.get('export_dir', '')}
    finally:
        context.operation_lock.release()
