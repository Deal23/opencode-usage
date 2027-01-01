"""Shared refresh and non-interactive commands; never request input implicitly."""
from contextlib import redirect_stdout
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
from xml.sax.saxutils import escape

from . import core, profiling
from .interaction import (LedgerDiff, configuration, discover, identity, local_source_enabled,
                          save_configuration, validate_device_name, validate_source)
from .locking import WorkspaceLockBusy, workspace_lock
from .workspace import state_path, organize_state, inbox, snapshot_files


REFRESH_TIMING_STAGES = ('backup', 'setup', 'collect', 'local_diff', 'import',
                         'publish', 'reference_costs', 'report', 'local_export', 'total')
DIAGNOSE_TIMING_STAGES = ('source', 'ledger', 'exchange', 'backup', 'report', 'total')
SCALE_METRIC_FIELDS = ('ledger_exists', 'ledger_bytes', 'ledger_rows', 'ledger_free_bytes',
                       'report_exists', 'report_html_bytes', 'backup_count', 'backup_bytes')


def _path_exists(path):
    """Best-effort existence check that treats symlinks as present."""
    try:
        return path.exists() or path.is_symlink()
    except Exception:
        return False


def _regular_file_bytes(path):
    """Return bytes only for a readable regular-file candidate, never a symlink."""
    try:
        if path.is_symlink() or not path.is_file():
            return None
        return path.stat().st_size
    except Exception:
        return None


def _backup_scale(home):
    """Return validated backup count/bytes without letting metrics fail doctor."""
    try:
        from . import safety
        paths = safety.backups(home)
        return len(paths), sum(path.stat().st_size for path in paths)
    except Exception:
        return None, None


def _ledger_free_bytes(db):
    """Whole pages SQLite can reuse, not an estimate of all unused space inside rows/pages."""
    try:
        page_size = db.execute('PRAGMA page_size').fetchone()[0]
        pages = db.execute('PRAGMA freelist_count').fetchone()[0]
        if type(page_size) is int and page_size > 0 and type(pages) is int and pages >= 0:
            return page_size * pages
    except (sqlite3.Error, TypeError, IndexError):
        pass  # An unavailable optional metric should not fail doctor.
    return None


def diagnose(home, config):
    checks = []
    timings = profiling.StageTimer(DIAGNOSE_TIMING_STAGES)
    scale = {field: None for field in SCALE_METRIC_FIELDS}
    with timings.stage('source'):
        try:
            if local_source_enabled(config):
                db = discover(config)
                if db is None:
                    raise ValueError('未找到数据库；请用 ocu init --db PATH 设置')
                with core.source_connection(db) as source:
                    core.source_rows(source)
                checks.append(dict(name='source', ok=True, path=str(db)))
            else:
                checks.append(dict(name='source', ok=True, skipped=True))
        except (OSError, ValueError, TypeError, sqlite3.Error) as exc:
            checks.append(dict(name='source', ok=False, error=str(exc)))
    ledger = home/'ledger.db'
    scale['ledger_exists'] = _path_exists(ledger)
    scale['ledger_bytes'] = _regular_file_bytes(ledger)
    if ledger.exists() or ledger.is_symlink():
        with timings.stage('ledger'):
            if ledger.is_symlink() or not ledger.is_file():
                checks.append(dict(name='ledger', ok=False, error='台账路径不是普通文件'))
            else:
                try:
                    with core.source_connection(ledger) as db:
                        result = db.execute('PRAGMA quick_check').fetchone()
                        from .safety import _schema_ok
                        if not _schema_ok(db):
                            raise ValueError('台账表结构不完整，请校验备份。')
                        scale['ledger_free_bytes'] = _ledger_free_bytes(db)
                        try:
                            rows = db.execute('SELECT COUNT(*) FROM usage').fetchone()[0]
                            if type(rows) is int and rows >= 0:
                                scale['ledger_rows'] = rows
                        except Exception:
                            pass
                    ok = bool(result) and result[0] == 'ok'
                    check = dict(name='ledger', ok=ok)
                    if not ok:
                        check['error'] = '完整性检查失败'
                    checks.append(check)
                except (OSError, ValueError, sqlite3.Error) as exc:
                    checks.append(dict(name='ledger', ok=False, error=str(exc)))
    if config.get('exchange'):
        with timings.stage('exchange'):
            try:
                folder = Path(config['exchange'])
                checks.append(dict(name='exchange', ok=folder.is_dir() and os.access(folder, os.W_OK),
                                   path=str(folder), transport='unknown'))
            except (OSError, ValueError, TypeError) as exc:
                checks.append(dict(name='exchange', ok=False, error=str(exc), transport='unknown'))
    try:
        from .reporting import report_settings
        from .prices import _validate_rules
        from .workspace import active_price_path
        from .reference_costs import legacy_snapshot
        if active_price_path(home).exists() or (home/'report-settings.json').exists() or legacy_snapshot(home):
            _validate_rules(report_settings(home)['prices'])
            legacy_snapshot(home)
            checks.append(dict(name='pricing', ok=True))
    except (ValueError, OSError) as exc:
        checks.append(dict(name='pricing', ok=False, error=str(exc)))
    with timings.stage('backup'):
        scale['backup_count'], scale['backup_bytes'] = _backup_scale(home)
    report = home/'reports'/'report.html'
    with timings.stage('report'):
        scale['report_exists'] = _path_exists(report)
        scale['report_html_bytes'] = _regular_file_bytes(report)
    timings.finish()
    return dict(ok=all(c['ok'] for c in checks), checks=checks,
                python=sys.version.split()[0], platform=sys.platform,
                workspace=str(home), encoding=sys.stdout.encoding,
                timings_ms=timings.as_dict(), scale=scale)


def diagnostic_bundle(home, config):
    """Allowlist fields instead of attempting to redact arbitrary exception text."""
    from . import __version__
    data = diagnose(home, config)
    safe = dict(version=__version__, python=data['python'], platform=data['platform'],
        encoding=data['encoding'], checks=[{k: c[k] for k in ('name', 'ok', 'skipped') if k in c} for c in data['checks']],
        timings_ms=data.get('timings_ms', {}), scale=data.get('scale', {}))
    last = state_path(home, 'last-sync.json')
    if last.exists():
        try:
            value = json.loads(last.read_text(encoding='utf-8'))
            if isinstance(value, dict):
                safe['last_sync'] = {key: value.get(key) for key in ('ok', 'records', 'at')}
                errors = value.get('errors', [])
                if not isinstance(errors, list):
                    errors = []
                safe['last_sync']['failed_stages'] = sorted({str(e).split(':', 1)[0].split(' ', 1)[0] for e in errors} & {'collect', 'import', 'export', 'report','pricing'})
        except (OSError, ValueError, TypeError):
            pass
    path = state_path(home, 'diagnostics.json')
    core.atomic_json(path, safe)
    return path


def schedule(output):
    """Generate opt-in task templates with the exact interpreter, no PATH dependency."""
    import subprocess
    command = ([sys.executable] if getattr(sys, 'frozen', False) else
               [sys.executable, '-m', 'opencode_usage']) + ['sync', '--no-open', '--json']
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise ValueError('任务文件已存在，未覆盖')
    if os.name == 'nt':
        # No encoding declaration: COM accepts a UTF-16 BSTR, while files are UTF-8.
        text = ('<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">'
                '<Triggers><LogonTrigger><Repetition><Interval>PT30M</Interval>'
                '<StopAtDurationEnd>false</StopAtDurationEnd></Repetition><Enabled>true</Enabled>'
                '</LogonTrigger></Triggers><Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>'
                '<StartWhenAvailable>true</StartWhenAvailable></Settings><Actions>'
                f'<Exec><Command>{escape(sys.executable)}</Command>'
                f'<Arguments>{escape(subprocess.list2cmdline(command[1:]))}</Arguments></Exec>'
                '</Actions></Task>')
        instructions = '在 Windows 任务计划程序中导入 XML；以当前用户运行，不要选择 SYSTEM。'
    elif sys.platform == 'darwin':
        import plistlib
        text = plistlib.dumps(dict(Label='local.ocusage.sync', ProgramArguments=command,
                                  StartInterval=1800, RunAtLoad=True)).decode('utf-8')
        instructions = '检查后放入 ~/Library/LaunchAgents，再使用 launchctl bootstrap 注册。'
    else:
        # A cron template is portable and does not require a user systemd session.
        import shlex
        text = '*/30 * * * * ' + shlex.join(command) + '\n'
        instructions = '检查后通过 crontab -e 添加此行。'
    with output.open('x', encoding='utf-8') as stream:
        stream.write(text)
    return dict(ok=True, path=str(output.resolve()), instructions=instructions,
                registered=False)


def run(args):
    output = io.StringIO()
    result = {}
    code = 0
    try:
        home = core.DEFAULT_LEDGER.parent
        with redirect_stdout(output), workspace_lock(home):
            config = configuration(home)
            if args.command == 'init':
                device = identity(config, home, lambda _: False)
                organize_state(home)
                import socket
                config['device'] = device
                config['device_name'] = validate_device_name(args.device_name or config.get('device_name') or socket.gethostname())
                if args.db:
                    config['db'] = str(validate_source(args.db))
                if args.exchange:
                    from .sync import configure_exchange
                    configure_exchange(home, config, args.exchange)
                core.atomic_json(home/'menu-config.json', config)
                result = dict(ok=True, workspace=str(home), device=device, config=config)
            elif args.command == 'sync':
                if not config.get('device_name'):
                    raise ValueError('请先运行 ocusage init 或 ocu 完成设备设置')
                device = identity(config, home, lambda _: False)
                organize_state(home)
                result = refresh(config, device, home, open_report=not args.no_open)
                if not result['ok']:
                    code = 1
                log_path = state_path(home, 'sync.log')
                log_path.parent.mkdir(parents=True, exist_ok=True)
                if log_path.exists() and log_path.stat().st_size > 2 * 1024 * 1024:
                    os.replace(log_path, state_path(home, 'sync.previous.log'))
                with log_path.open('a', encoding='utf-8') as log:
                    log.write(json.dumps(result, ensure_ascii=False) + '\n')
            elif args.command == 'doctor':
                result = diagnose(home, config)
                code = 0 if result['ok'] else 1
            elif args.command == 'schedule':
                result = schedule(args.output)
            else:
                from .sync import status
                result = dict(ok=True, workspace=str(home), sync=status(home))
                path = state_path(home, 'last-sync.json')
                if path.exists():
                    result['last_run'] = json.loads(path.read_text(encoding='utf-8'))
    except (ValueError, OSError, sqlite3.Error) as exc:
        result = dict(ok=False, error=str(exc), at=datetime.now(timezone.utc).isoformat())
        code = 3 if isinstance(exc, WorkspaceLockBusy) else 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print(output.getvalue(), end='')
        print(json.dumps(result, ensure_ascii=False, indent=2))
    if code:
        raise SystemExit(code)
    return result


def refresh(config, device, home, request_input=None, open_report=None, *, local_export=False):
    """Shared refresh; only an interactive frontend requests a full local export."""
    timings = profiling.StageTimer(REFRESH_TIMING_STAGES)
    with LedgerDiff(core.DEFAULT_LEDGER) as ledger_diff:
        return _refresh(config, device, home, ledger_diff, request_input=request_input,
                        open_report=open_report, timings=timings, local_export=local_export)


def _finish_refresh(result, home, timings):
    timings.finish()
    result['timings_ms'] = timings.as_dict()
    core.atomic_json(state_path(home, 'last-sync.json'), result)
    return result


def _refresh(config, device, home, ledger_diff, request_input=None, open_report=None, timings=None, *, local_export=False):
    from . import actions, dashboard, maintenance, sync
    if timings is None:
        timings = profiling.StageTimer(REFRESH_TIMING_STAGES)
    ledger = core.DEFAULT_LEDGER
    collect_local = local_source_enabled(config)
    with timings.stage('backup'):
        maintenance.refresh_backup(home)
    errors = []
    with timings.stage('setup'):
        if config.get('price_sync_file') and not config.get('active_price_file'):
            try:
                from .prices import sync_file
                count = sync_file(home, config['price_sync_file'], config.get('price_sync_mode', 'append'))
                actions.notice(f'价格规则已同步：{count} 条。', 'ok')
            except (ValueError, OSError) as exc:
                errors.append(f'pricing: {exc}')
                actions.notice(f'价格同步未完成：{exc}；保留原有价格。', 'warn')
        legacy = Path.home()/'.local/share/opencode/reports/ocstats-ledger.db'
        if collect_local and legacy.is_file() and not config.get('legacy_migrated'):
            count = dashboard.migrate_legacy(legacy, ledger, device, config['device_name'])
            config['legacy_migrated'] = True
            actions.notice(f'旧台账已合入 {count} 条，原文件保持不变。', 'ok')
    db, local_sessions = None, []
    collected = False if collect_local else None  # A skipped source must not publish a failed heartbeat.
    with timings.stage('collect'):
        try:
            db = discover(config)
            if db is None and collect_local:
                db = request_input('source', core.DEFAULT_DB) if request_input else None
                if db is None:
                    raise ValueError('未找到本机数据库，请运行 ocu init --db PATH')
            if db is not None:
                with core.source_connection(db) as source:
                    source.execute('BEGIN')
                    core.collect(source, ledger, device, config['device_name'], incremental=True)
                    collected = True
                    try:
                        dashboard.refresh_metadata(source, ledger)
                        from .reporting import report_settings
                        local_sessions = dashboard.current_sessions(source, report_settings(home))
                    except (ValueError, OSError, sqlite3.Error) as exc:
                        errors.append(f'collect: 会话信息更新失败：{exc}')
                        actions.notice(f'用量已保存，但会话信息更新失败：{exc}', 'warn')
        except (ValueError, OSError, sqlite3.Error) as exc:
            errors.append(f'collect: {exc}')
            actions.notice(f'采集未完成：{exc}；仍展示已保存历史。', 'warn')
            if db is not None:
                actions.notice(f'本次源数据库：{db.resolve()}')
        if db is not None and db.is_file():
            config['db'] = str(db.resolve())
        save_configuration(home, config)
        collection_path = state_path(home, 'collection-status.json')
        previous = json.loads(collection_path.read_text(encoding='utf-8')) if collection_path.exists() else {}
        now = datetime.now(timezone.utc).isoformat()
        core.atomic_json(collection_path, dict(ok=collected, checked_at=now,
            last_success=now if collected else previous.get('last_success')))
    with timings.stage('local_diff'):
        local_added, local_changed = ledger_diff.changes()
        ledger_diff.checkpoint()
    with timings.stage('import'):
        retry_dir = inbox(home)
        paths = snapshot_files(retry_dir) + snapshot_files(home/'imports')
        exchange = Path(config['exchange']).resolve() if config.get('exchange') else None
        if exchange:
            own = sync.publication_names(device)
            paths += [p for p in snapshot_files(exchange) if p.name not in own]
        skipped = failures = metadata_updated = 0
        unique = {}
        for path in paths:
            unique.setdefault(path.resolve(), path)
        for saved in sorted(unique.values()):
            try:
                # Accepting another source can consume its content-addressed retry
                # item after discovery. That is a success, not a missing input error.
                if saved.parent == retry_dir and not saved.exists() and not saved.is_symlink():
                    continue
                if not saved.is_file():
                    raise ValueError('快照不是普通文件')
                data = core.read_snapshot(saved)
                if exchange and saved.parent.resolve() == exchange and data['device'] == device:
                    skipped += 1
                    continue
                digest = sync._incoming_hash(saved, data)
                if (exchange and saved.parent.resolve() == exchange and
                        not sync.current_exchange_snapshot(saved, data, digest=digest)):
                    skipped += 1
                    continue
                if sync.skip_received(home, data, saved, digest=digest):
                    skipped += 1
                    continue
                aliases = config.setdefault('device_aliases', {})
                if data['version'] == 1 and data['device'] not in aliases:
                    aliases[data['device']] = request_input('legacy', data) if request_input else data['device']
                merged = sync.accept(home, saved, data, ledger, aliases.get(data['device']) if data['version'] == 1 else None, digest=digest)
                metadata_updated += merged['metadata_updated']
                config.pop('processed_snapshots', None)
                save_configuration(home, config)
            except (ValueError, OSError, sqlite3.Error) as exc:
                failures += 1
                errors.append(f'import {saved.name}: {exc}')
                actions.notice(f'快照未合入：{saved.name} · {exc}；请保留源文件后重试。', 'warn')
        added, changed = ledger_diff.changes()
    with timings.stage('publish'):
        if config.get('exchange'):
            try:
                sync.read_heartbeats(home, config['exchange'])
            except (OSError, ValueError) as exc:
                errors.append(f'import: 设备状态读取失败：{exc}')
                actions.notice(f'设备状态读取失败：{exc}；已合并用量保留。', 'warn')
    config['pending_snapshots'] = config['last_failures'] = failures
    save_configuration(home, config)
    if not ledger.is_file():
        advice = '请修复源数据库读取问题后重新刷新。' if collect_local else '请先导入快照，或在 设置 → 高级 → 数据源 指定数据库。'
        actions.notice('尚无可用台账，本次不生成报告或导出。' + advice, 'warn')
        result = dict(ok=not collect_local and not errors, errors=errors, records=0, at=datetime.now(timezone.utc).isoformat())
        return _finish_refresh(result, home, timings)
    published = None
    if config.get('exchange'):
        with timings.stage('publish'):
            try:
                published = sync.publish(home, ledger, device, config)
                scope = '全部历史' if config.get('relay_history') else '本机来源'
                privacy = '含标题/路径，请仅用于可信设备' if config.get('sync_metadata') else '仅用量'
                if config.get('sync_locks') is True:
                    privacy = ('含标题/路径、' if config.get('sync_metadata') else '含') + '手动计价，请仅用于可信设备'
                actions.notice(f'已发布{scope}快照 · {privacy} · {actions.snapshot_storage_label(published)}；云盘传输待同步工具确认。', 'ok')
            except (ValueError, OSError, sqlite3.Error) as exc:
                errors.append(f'export: {exc}')
                actions.notice(f'发布失败：{exc}；继续生成本地报告。', 'warn')
    local_summary = f'本机新增 {local_added} 条' if local_added else '本机无新增'
    summary = [local_summary if collect_local else '已按设置跳过本机采集']
    for label, value in (('本机用量更新', local_changed), ('导入新增', added), ('导入用量更新', changed)):
        if value:
            summary.append(f'{label} {value} 条')
    if metadata_updated:
        summary.append(f'会话信息补齐/更新 {metadata_updated} 个')
    if failures:
        summary.append(f'{failures} 份导入失败')
    actions.notice(' · '.join(summary), 'warn' if errors else 'ok')
    with timings.stage('reference_costs'):
        try:
            from .reference_costs import refresh as refresh_costs
            refresh_costs(ledger, home)
            from .prices import missing_models
            missing = missing_models(home)
            if missing:
                actions.notice(f"参考费用缺价：{len(missing)} 个模型、{sum(g['messages'] for g in missing):,} 条消息、{sum(g['tokens'] for g in missing):,} token；合计仅包含已知费用。数据 → 模型参考价格 → p 补价。", 'warn')
        except (ValueError, OSError, sqlite3.Error) as exc:
            errors.append(f'pricing: {exc}')
            actions.notice(f'参考费用更新失败：{exc}', 'warn')
    with timings.stage('report'):
        generated, reused = maintenance.refresh_report(home, device, local_sessions, config, open_report)
        if not generated:
            errors.append('report: 报告生成失败')
    result = dict(ok=not errors, report_updated=generated, report_reused=reused, errors=errors, records=ledger_diff.count(),
        imported=dict(added=added, updated=changed, metadata_updated=metadata_updated, skipped=skipped, failed=failures),
        at=datetime.now(timezone.utc).isoformat())
    if published is not None:
        result['published'] = published
    if local_export:
        with timings.stage('local_export'):
            try:
                result.update(actions.auto_export(home, ledger, device, config))
            except (ValueError, OSError, sqlite3.Error) as exc:
                result['ok'] = False
                errors.append(f'export: {exc}')
                actions.notice(f'本地快照导出未完成：{exc}；已保存的数据和报告保留。', 'warn')
    return _finish_refresh(result, home, timings)
