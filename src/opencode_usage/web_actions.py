"""Browser settings operations with explicit menu-owned dependencies."""
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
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


def _price_action(home, device, action, data, progress=None):
    from . import prices
    from .pricing import rules as rule_files, history
    from .reference_costs import refresh as refresh_costs

    if action == 'prices-get':
        from .pricing.engine import SHARED_PROVIDERS
        groups = prices.missing_models(home)
        for group in groups:
            group['fields'] = sorted(group['fields'])
        path, _, rules, version = prices.price_file(home)
        return {'path': str(path.resolve()), 'missing': groups, 'rules': rules, 'shared': SHARED_PROVIDERS,
                'version': version, 'latest': prices.latest_prices(home)}

    if action == 'prices-history':
        return history.listing(home, data.get('offset', 0))
    if action == 'prices-undo':
        if data.get('confirm') is not True:
            raise ValueError('撤销需要确认')
        history.undo(home, data.get('id'))
        rendered = actions.show_report(device, open_report=False)
        return dict(message='已撤销。' if rendered is not None else '已撤销，请重新生成报告。', reload=rendered is not None)
    if action == 'prices-export':
        return dict(csv=rule_files.export_csv(prices.price_file(home)[2]))
    if action in ('prices-batch-preview', 'prices-batch-save'):
        return rule_files.batch(home, data, action.endswith('-save'))
    override = action in ('prices-override-preview', 'prices-override-save')
    mode = data.get('mode', 'rate')
    rule = data.get('rule')
    required = ('provider', 'model', 'currency') if override else ('provider', 'model', 'currency', 'effective_from')
    if override and mode in ('auto','total'):
        required = ()
    if not isinstance(rule, dict) or any(not isinstance(rule.get(k), str) or not rule[k].strip() for k in required):
        raise ValueError('请填写供应商、模型、币种及规则生效日期。')
    if any(not isinstance(rule.get(k,''), str) for k in ('provider','model','source')):
        raise ValueError('供应商、模型或来源无效')
    if set(rule) - {*required, 'provider','model','currency','source','fixed_fx','multiplier','context_rates', *core.COUNTS}:
        raise ValueError('价格规则包含无效字段。')
    if required and not any(rule.get(k) is not None for k in core.COUNTS):
        raise ValueError('请至少填写一项单价，免费请输入 0。')
    save = action.endswith('-save')
    if save and data.get('confirm') is not True:
        raise ValueError('保存价格需要确认。')
    if override:
        result = prices.override_messages(home, rule, data.get('ids'), save=save, digest=data.get('digest'),
                                          mode=mode, filters=data.get('filters'), amount=data.get('amount'), progress=progress)
        if not save:
            return result
        costs = {change['id']: change['after'] for change in result['changes']}
        message = f"已覆盖 {result['count']} 条消息的参考费用，价格文件和原始费用不变。"
    else:
        options = dict(replace_index=data.get('replace_index'), version=data.get('version'), bands=data.get('bands'))
        count = prices.preview_rule(home, rule, **options)
        if not save:
            return {'count': count}
        saved = prices.save_rule(home, dict(rule, updated_at=datetime.now(timezone.utc).isoformat()), **options)
        try:
            costs = refresh_costs(home/'ledger.db', home, only_rule=saved)
        except (ValueError, OSError, sqlite3.Error) as exc:
            raise ValueError(f'价格已保存，但补算失败：{exc}；请刷新报告。') from exc
        message = f'价格已保存；补算 {len(costs)} 条缺价消息。'
    rendered = actions.show_report(device, open_report=False)
    reload = (result['count'] if override else len(costs)) > 100 and rendered is not None
    details = {}
    if rendered and not reload:
        for row in rendered.get('rows', ()):
            if row['message_id'] in costs:
                details[row['message_id']] = {k: row[k] for k in ('price_source','locked_rate','saving','lock') if k in row}
    return {'costs': {} if reload else costs, 'reload': reload, 'updated': rendered is not None, 'details': details,
            'message': message + ('报告已更新。' if rendered is not None else '报告更新失败，请稍后刷新。')}


def _backup_action(context, action, data):
    home, config, device = context.home, context.config, context.device
    if action in ('workspace-backup', 'workspace-recover', 'backup-inspect'):
        from .workspace_backup import manage
        return manage(home, action, data)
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


def _import_action(context, data, confirm):
    home, config = context.home, context.config
    value = data.get('path')
    if not isinstance(value, str) or not value.strip():
        raise ValueError('请输入快照路径。')
    source = local_path(value.strip())
    snapshot = core.verified_snapshot(source)
    info = actions.preview(snapshot, core.DEFAULT_LEDGER)
    digest = core.content_hash(snapshot)
    if info['conflicts']:
        raise ValueError('快照存在身份冲突，未写入。')
    if not confirm:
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


def _sync_settings_action(context, data):
    from .sync import configure_exchange

    home, config = context.home, context.config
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


def _price_file_action(context, data):
    home, config = context.home, context.config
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
                sync_file(home, config['active_price_file'], 'overwrite' if data.get('merge_shared') is True else 'append')
            except (ValueError, OSError) as exc:
                if '价格规则冲突' in str(exc):
                    raise ValueError(f'{exc}。可备份本地并采用共享文件中的同键价格。') from exc
                if data.get('confirm_local') != 'LOCAL':
                    raise ValueError(f'无法合并共享价格：{exc}；本地价格可能过期，需确认切回。') from exc
        config.pop('active_price_file', None)
    core.atomic_json(home/'menu-config.json', config)
    return {'message': '价格文件设置已保存。'}


def _export_action(context, action, data):
    home, config, device = context.home, context.config, context.device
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


def _settings_action(context, action, data):
    from .reporting import settings as report_settings, validate

    home, config = context.home, context.config
    current = report_settings(home)
    if action == 'settings-save':
        candidate = {k: v for k, v in current.items() if k not in ('tz', 'label')}
        for key in ('timezone_offset', 'usd_to_cny'):
            value = data.get(key)
            if type(value) not in (int, float):
                raise ValueError('请输入有效的时区和汇率。')
            candidate[key] = value
        if 'fx_history' in data:
            candidate['fx_history'] = data['fx_history']
        validate(candidate)
        check_updates = data.get('check_updates')
        if type(check_updates) is not bool:
            raise ValueError('更新检查设置无效。')
        core.atomic_json(home/'report-settings.json', candidate)
        config['check_updates'] = check_updates
        core.atomic_json(home/'menu-config.json', config)
        current = report_settings(home)
    from .workspace import price_path
    return {'timezone_offset': current['timezone_offset'], 'usd_to_cny': current['usd_to_cny'], 'fx_history': current.get('fx_history', {}),
            'check_updates': config.get('check_updates', True), 'exchange': config.get('exchange', ''), 'price_sync_file': config.get('price_sync_file', ''), 'price_sync_mode': config.get('price_sync_mode', 'append'),
            'sync_metadata': config.get('sync_metadata', False), 'relay_history': config.get('relay_history', False),
            'compress_snapshots': config.get('compress_snapshots', False), 'compress_exports': compression_enabled(config, 'compress_exports'),
            'keep_latest_custom_export': custom_export_retention(config),
            'compress_backups': compression_enabled(config, 'compress_backups'),
            'device_name': config.get('device_name', ''), 'db': config.get('db', ''),
            'workspace': str(home.resolve()), 'price_path': config.get('active_price_file') or str(price_path(home, 'model-prices.json').resolve()), 'active_price_file': config.get('active_price_file', ''), 'export_dir': config.get('export_dir', '')}


def settings_from_browser(context, action, data):
    """Dispatch one browser settings action without importing the menu loop."""

    home, config, device = context.home, context.config, context.device
    if action == 'view-get':
        from .maintenance import load
        return load(state_path(home, 'view.json')) or None
    if action in ('job-status', 'job-cancel'):
        job = getattr(context, 'job', None)
        if not job or job['id'] != data.get('job'):
            return {'phase':'等待任务','n':0}
        if action == 'job-cancel' and job['phase'] != '提交费用':
            job['cancel'] = True
        return dict(job)
    if not context.operation_lock.acquire(blocking=False):
        raise ValueError('OCU 正在执行其他操作，请稍后再试。')
    try:
        if context.restart_required.is_set():
            raise ValueError('请退出并重新运行 OCU。')
        if action == 'view-save':
            if not isinstance(data.get('view'),dict):
                raise ValueError('视图偏好无效')
            core.atomic_json(state_path(home,'view.json'),data['view'])
            return {}
        if action in ('workspace-backup', 'workspace-recover', 'backup-inspect',
                      'backup-settings-save', 'backup-create', 'backup-list', 'backup-restore'):
            return _backup_action(context, action, data)
        if action in ('expenses-get','expenses-save','expenses-delete'):
            from .expenses import manage
            return manage(home, action, data)
        if action == 'schedule-get':
            from .maintenance import load
            return dict(minutes=config.get('refresh_minutes',0), pricing=config.get('sync_locks',False),
                        last=load(state_path(home,'scheduled.json')), sync=load(state_path(home,'last-sync.json')))
        if action == 'schedule-save':
            minutes, locks = data.get('minutes'), data.get('pricing')
            if type(minutes) is not int or not 0 <= minutes <= 1440 or type(locks) is not bool:
                raise ValueError('刷新间隔必须是 0–1440 的整数分钟')
            if locks and data.get('confirm') is not True:
                raise ValueError('交换手动计价需确认')
            candidate = dict(config, refresh_minutes=minutes, sync_locks=locks)
            core.atomic_json(home/'menu-config.json', candidate)
            config.update(candidate)
            return {'message':'自动刷新和交换选项已保存。'}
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
        if action in ('export-csv', 'export-snapshot', 'export-dir-save'):
            return _export_action(context, action, data)
        if action.startswith('prices-'):
            if action.startswith('prices-override-') and isinstance(data.get('job'), str):
                context.job = dict(id=data['job'],phase='准备',n=0,cancel=False)
                def progress(phase, n):
                    context.job.update(phase=phase,n=n)
                    if context.job['cancel']:
                        raise ValueError('已取消，未更改参考费用。')
                try:
                    return _price_action(home, device, action, data, progress)
                finally:
                    context.job = None
            return _price_action(home, device, action, data)
        if action == 'diagnose':
            from .automation import diagnose
            result = diagnose(home, config)
            labels = {'source': '本机数据库', 'ledger': '历史台账', 'exchange': '交换目录', 'pricing': '价格设置'}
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
            return _import_action(context, data, action == 'import-confirm')
        if action == 'sync-save':
            return _sync_settings_action(context, data)
        if action == 'price-file-save':
            return _price_file_action(context, data)
        return _settings_action(context, action, data)
    finally:
        context.operation_lock.release()
