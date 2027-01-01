import io
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from opencode_usage import core, menu
from opencode_usage.workspace import state_path, organize_state


class SyncTests(unittest.TestCase):
    def test_usd_prices_follow_configured_exchange_rate(self):
        from opencode_usage.reporting import report_settings
        from opencode_usage.dashboard import estimate
        core.atomic_json(self.home/'report-settings.json', {'usd_to_cny': 7})
        core.atomic_json(self.home/'model-prices.json', [dict(provider='example', model='model', effective_from='2026-01-01', currency='USD', input=0.1, output=0.5, cache_read=0.01)])
        row = dict(zip(core.FIELDS, ('m', 's', 1794960000000, 'example', 'model', 1000000, 1000000, 0, 1000000, 0, 0)))
        cost, missing = estimate(row, {}, report_settings(self.home))
        self.assertAlmostEqual(cost, (0.1 + 0.5 + 0.01) * 7)
        self.assertFalse(missing)

    def test_reference_and_missing_cache_write(self):
        from opencode_usage.reporting import report_settings
        from opencode_usage.dashboard import estimate
        core.atomic_json(self.home/'model-prices.json', [dict(provider='example', model='model', effective_from='2026-01-01', input=8, output=28, cache_read=2)])
        row = dict(zip(core.FIELDS, ('m', 's', 1794960000000, 'example', 'model', 1000000, 1000000, 0, 1000000, 0, 0)))
        self.assertEqual(estimate(row, {}, report_settings(self.home)), (38, False))
        row['cache_write'] = 1
        self.assertEqual(estimate(row, {}, report_settings(self.home)), (0, True))

    def test_price_files_use_effective_dates_and_explicit_precedence(self):
        from opencode_usage.reporting import price_rule_index, report_settings, settings
        from opencode_usage.dashboard import estimate
        price = dict(provider='opencode', model='big-pickle', effective_from='2026-11-17', input=3, output=4, reasoning=4, cache_read=1, cache_write=3)
        core.atomic_json(self.home/'model-prices.json', [price])
        core.atomic_json(self.home/'report-settings.json', {'prices': [dict(price, input=5)]})
        effective = report_settings(self.home)
        row = dict(zip(core.FIELDS, ('m', 's', 1794960000000, 'opencode', 'big-pickle', 1000000, 0, 0, 0, 0, 0)))
        self.assertEqual(estimate(row, {}, effective), (5, False))
        self.assertEqual(estimate(row, {}, effective, price_index=price_rule_index(effective)), (5, False))
        self.assertEqual(len(settings(self.home)['prices']), 1)
        core.atomic_json(self.home/'report-settings.json', {'prices': []})
        self.assertEqual(estimate(row, {}, report_settings(self.home)), (3, False))
        (self.home/'model-prices.json').unlink()
        self.assertEqual(estimate(row, {}, report_settings(self.home)), (0, True))
        row['created_ms'] = 0
        self.assertEqual(estimate(row, {}, report_settings(self.home)), (0, True))

    def test_menu_refresh_exports_complete_snapshot_without_opening(self):
        from opencode_usage.dashboard import metadata_schema
        core.store([self.row], self.ledger)
        with closing(core.connect(self.ledger)) as db, db:
            metadata_schema(db)
            db.execute('INSERT INTO session_meta(session_id,title,project) VALUES (?,?,?)', (self.row['session_id'], 'private title', '/private/project'))
        config = {'device_name': 'local', 'open_browser': True, 'db': str(self.home/'missing.db')}
        with patch.object(core, 'DEFAULT_LEDGER', self.ledger), patch('opencode_usage.actions.open_path') as opener, patch('sys.stdout', io.StringIO()):
            result = menu.refresh(config, 'local', self.home, interactive=False)
        opener.assert_not_called()
        snapshot = core.read_snapshot(result['export'])
        self.assertEqual(snapshot['sessions'][0]['title'], 'private title')
        self.assertEqual(snapshot['sessions'][0]['project'], '/private/project')
        self.assertEqual(len(snapshot['records']), 1)
        self.assertTrue((self.home/'reports/report.txt').is_file())
        self.assertFalse(result['ok'])  # Missing source is reported, saved history is still exported.
        exported = Path(result['export'])
        self.assertTrue(exported.name.endswith('.snapshot.json.gz'))
        self.assertEqual(result['export_info']['format'], 'gzip')
        before = exported.read_bytes(), exported.stat().st_mtime_ns
        with patch.object(core, 'DEFAULT_LEDGER', self.ledger), patch('opencode_usage.actions.open_path'), \
             patch.object(core, 'atomic_json', wraps=core.atomic_json) as writes, patch('sys.stdout', io.StringIO()):
            second = menu.refresh(config, 'local', self.home, interactive=False)
        self.assertFalse(result['export_reused'])
        self.assertTrue(second['export_reused'])
        self.assertEqual(result['export'], second['export'])
        self.assertEqual((exported.read_bytes(), exported.stat().st_mtime_ns), before)
        written = [Path(call.args[0]) for call in writes.call_args_list]
        status = state_path(self.home, 'last-sync.json')
        self.assertEqual(written.count(status), 1)
        self.assertNotIn(self.home/'menu-config.json', written)
        self.assertNotIn(exported, written)
        self.assertEqual(json.loads(status.read_text(encoding='utf-8')), second)
        self.assertGreaterEqual(second['timings_ms']['total'], second['timings_ms']['local_export'])

    def test_menu_refresh_reports_export_failure(self):
        core.store([self.row], self.ledger)
        config = {'device_name': 'local', 'db': str(self.home/'missing.db')}
        with patch.object(core, 'DEFAULT_LEDGER', self.ledger), patch.object(menu.actions, 'auto_export', side_effect=OSError('disk full')), patch('opencode_usage.actions.open_path'), patch('sys.stdout', io.StringIO()) as output:
            result = menu.refresh(config, 'local', self.home, interactive=False)
        self.assertFalse(result['ok'])
        self.assertTrue(any('export:' in error for error in result['errors']))
        self.assertIn('本地快照导出未完成', output.getvalue())
        self.assertTrue((self.home/'reports/report.txt').exists())

    def test_headless_visual_report_shows_html_path_not_markdown(self):
        from opencode_usage import actions
        page = self.home/'reports/report.html'
        page.parent.mkdir()
        page.write_text('html', encoding='utf-8')
        linux_os = SimpleNamespace(name='posix', environ={'DISPLAY': '', 'WAYLAND_DISPLAY': ''})
        with patch.object(actions, 'os', linux_os), patch.object(actions.sys, 'platform', 'linux'), patch.object(actions.webbrowser, 'open') as browser, patch('sys.stdout', io.StringIO()) as output:
            actions.view_report(self.home)
        browser.assert_not_called()
        self.assertIn(str(page.resolve()), output.getvalue())

    def test_data_menu_has_no_manual_snapshot_export(self):
        with patch('opencode_usage.menu.prompt', side_effect=['2', '0']), patch.object(menu, 'sync_preferences') as sync, patch.object(core, 'export') as export, patch('sys.stdout', io.StringIO()) as output:
            menu.data_menu(self.home, {'device_name': 'local'}, 'local')
        sync.assert_called_once()
        export.assert_not_called()
        self.assertIn('[2] 同步设置', output.getvalue())
        self.assertNotIn('[2] 导出', output.getvalue())

    def test_help_describes_all_menu_actions(self):
        from opencode_usage.help import TOPICS, DATA, SETTINGS, ADVANCED, explain
        self.assertEqual([title for title, _ in TOPICS.values()], ['刷新与报告', '数据', '会话', '设置', '参考说明'])
        self.assertEqual([title for title, _ in DATA.values()][:5], ['导入', '同步设置', '导出 CSV', '打开目录', '模型参考价格'])
        self.assertEqual([title for title, _ in SETTINGS.values()], ['设备名称', '偏好', '报表', '更新', '高级'])
        self.assertIs(SETTINGS['5'][1], ADVANCED)
        with patch('sys.stdout', io.StringIO()) as output:
            explain('帮助', TOPICS)
        text = output.getvalue()
        for label in ('完整累计快照', 'RESTORE', '帮助 → 数据 → 导出 CSV', '帮助 → 设置 → 高级 → 诊断'):
            self.assertIn(label, text)

    def test_help_expands_only_selected_action(self):
        from opencode_usage.help import show
        with patch('opencode_usage.help.prompt', side_effect=['2', '3', '', '0', '0']), patch('sys.stdout', io.StringIO()) as output:
            show(self.home)
        text = output.getvalue()
        self.assertIn('帮助 → 数据 → 导出 CSV', text)
        self.assertIn('reference-costs.csv', text)
        self.assertNotIn('恢复需输入 RESTORE', text)

    def test_report_preferences_validate_before_saving_and_preserve_prices(self):
        from opencode_usage.reporting import settings
        core.atomic_json(self.home/'report-settings.json', {'timezone_offset': 8, 'usd_to_cny': 7, 'prices': []})
        with patch('opencode_usage.menu.prompt', side_effect=['1', '99', '1', '5.5', '2', 'nan', '2', '7.2', '0']), patch('sys.stdout', io.StringIO()):
            menu.report_preferences(self.home)
        saved = settings(self.home)
        self.assertEqual(saved['timezone_offset'], 5.5)
        self.assertEqual(saved['usd_to_cny'], 7.2)
        self.assertEqual(saved['prices'], [])

    def test_settings_read_only_navigation_does_not_write_config(self):
        config = {'device_name': 'local'}
        with patch('opencode_usage.menu.prompt', side_effect=['2', '0', '3', '0', '5', '0', '0']), patch.object(core, 'atomic_json') as write, patch('sys.stdout', io.StringIO()):
            menu.settings_menu(self.home, config, 'local')
        write.assert_not_called()

    def test_sync_preferences_require_exchange_and_privacy_confirmation(self):
        config = {'device_name': 'local'}
        with patch('opencode_usage.menu.prompt', side_effect=['2', '3', '0']), patch.object(core, 'atomic_json') as write, patch('sys.stdout', io.StringIO()):
            menu.sync_preferences(self.home, config)
        write.assert_not_called()
        config['exchange'] = str(self.home/'exchange')
        with patch('opencode_usage.menu.prompt', side_effect=['2', 'n', '2', 'y', '3', '0']), patch('sys.stdout', io.StringIO()):
            menu.sync_preferences(self.home, config)
        self.assertTrue(config['sync_metadata'])
        self.assertTrue(config['relay_history'])

    def test_backup_retention_setting_is_with_backups(self):
        config = {'device_name': 'local'}
        with patch('opencode_usage.menu.prompt', side_effect=['k', '8']), patch('sys.stdout', io.StringIO()):
            menu.settings_action(self.home, config, 'local', '7')
        self.assertEqual(config['backup_keep'], 8)

    def test_terminal_backup_compression_toggles_only_new_backup_preference(self):
        config = {'device_name': 'local', 'backup_keep': 8, 'compress_exports': True, 'compress_snapshots': False}
        path = self.home/'menu-config.json'
        core.atomic_json(path, config)
        original = path.read_bytes()
        core.store([self.row], self.ledger)
        existing = menu.safety.backup(self.home, 'fixture')
        self.assertEqual(existing.suffix, '.db')
        old_contents = existing.read_bytes()
        for operation, expected in [('0', False), ('z', True), ('z', False)]:
            with self.subTest(operation=operation, expected=expected):
                with patch.object(menu, 'prompt', side_effect=['5', '3', operation, '0', '0']), patch('sys.stdout', io.StringIO()) as output:
                    menu.settings_menu(self.home, config, 'local')
                self.assertIn('[z] 压缩新台账备份', output.getvalue())
                self.assertIn('旧版 OCU 无法恢复压缩备份', output.getvalue())
                if operation == '0':
                    self.assertEqual(path.read_bytes(), original)
                saved = menu.configuration(self.home)
                self.assertIs(saved.get('compress_backups', False), expected)
                self.assertEqual(saved, config)
                self.assertIs(saved['compress_exports'], True)
                self.assertIs(saved['compress_snapshots'], False)
                self.assertEqual(saved['backup_keep'], 8)
                self.assertEqual(menu.safety.backups(self.home), [existing])
                self.assertEqual(existing.read_bytes(), old_contents)

    def test_file_config_rejects_non_boolean_backup_compression(self):
        path = self.home/'menu-config.json'
        for invalid in ('false', 0, 1, None):
            with self.subTest(value=invalid):
                core.atomic_json(path, {'compress_backups': invalid, 'compress_exports': True})
                before = path.read_bytes()
                with self.assertRaisesRegex(ValueError, 'compress_backups'):
                    menu.configuration(self.home)
                self.assertEqual(path.read_bytes(), before)

    def test_empty_inbox_cleanup_permission_error_is_nonfatal(self):
        from opencode_usage.workspace import organize_inbox
        (self.home/'imports').mkdir()
        with patch.object(Path, 'rmdir', side_effect=PermissionError('busy')), patch('sys.stdout', io.StringIO()) as output:
            organize_inbox(self.home)
        self.assertTrue((self.home/'imports').exists())
        self.assertIn('不影响使用', output.getvalue())

    def test_cli_report_csv_is_explicit(self):
        import subprocess
        import sys
        core.store([self.row], self.ledger)
        snapshot = self.home/'source.json'
        core.export(self.ledger, 'local', snapshot)
        dest = self.home/'output/report.html'
        command = [sys.executable, '-m', 'opencode_usage', 'report', str(snapshot), '--output', str(dest)]
        subprocess.run(command, capture_output=True, check=True)
        self.assertFalse((dest.parent/'total.csv').exists())
        subprocess.run(command+['--csv'], capture_output=True, check=True)
        self.assertTrue((dest.parent/'total.csv').exists())
        self.assertTrue((dest.parent/'reference-costs.csv').exists())

    def test_legacy_inbox_migration_preserves_unknown_and_conflicts(self):
        from opencode_usage.workspace import organize_inbox, inbox
        legacy = self.home/'imports'
        legacy.mkdir()
        source = legacy/'pending.snapshot.json'
        source.write_bytes(b'pending')
        unknown = legacy/'personal.txt'
        unknown.write_bytes(b'keep')
        organize_inbox(self.home)
        self.assertEqual((inbox(self.home)/source.name).read_bytes(), b'pending')
        self.assertTrue(unknown.exists())
        source.write_bytes(b'conflict')
        with self.assertRaises(ValueError):
            organize_inbox(self.home)
        self.assertEqual(source.read_bytes(), b'conflict')
        self.assertEqual((inbox(self.home)/source.name).read_bytes(), b'pending')

    def test_empty_legacy_inbox_removed_without_creating_state(self):
        from opencode_usage.workspace import organize_inbox
        (self.home/'imports').mkdir()
        organize_inbox(self.home)
        self.assertFalse((self.home/'imports').exists())
        self.assertFalse((self.home/'.state').exists())

    def test_data_menu_import_uses_single_path_prompt_and_no_report_on_cancel(self):
        source = self.home/'external.snapshot.json'
        with patch('opencode_usage.menu.prompt', side_effect=['1', str(source), '0']) as ask, patch('opencode_usage.menu.merge_files', return_value=dict(added=0, updated=0, metadata_updated=0)), patch('opencode_usage.menu.show_report') as report, patch('sys.stdout', io.StringIO()):
            menu.data_menu(self.home, {}, 'local')
        self.assertEqual(ask.call_count, 3)
        report.assert_not_called()

    def test_view_report_does_not_refresh_or_sync(self):
        core.atomic_json(self.home/'menu-config.json', {'device_name': 'local', 'check_updates': False})
        with patch.object(core, 'DEFAULT_LEDGER', self.ledger), patch('opencode_usage.menu.identity', return_value='local'), patch('opencode_usage.menu.prompt', side_effect=['v', '3']), patch.object(menu, 'session_menu', return_value=['opencode']), patch('opencode_usage.menu.refresh') as refresh, patch('opencode_usage.actions.view_report') as view, patch('sys.stdout', io.StringIO()):
            self.assertEqual(menu._main(), ['opencode'])
        self.assertEqual(view.call_args.args, (self.home,))
        self.assertFalse(view.call_args.kwargs['active']())
        with self.assertRaises(ValueError):
            view.call_args.kwargs['refresh']()
        refresh.assert_not_called()

    def test_web_settings_validate_and_backup_restore_requires_confirmation(self):
        core.atomic_json(self.home/'menu-config.json', {'device_name': 'local', 'check_updates': False})
        with patch.object(core, 'DEFAULT_LEDGER', self.ledger), patch('opencode_usage.menu.identity', return_value='local'), patch('opencode_usage.menu.prompt', side_effect=['v', '0']), patch('opencode_usage.actions.view_report') as view, patch('sys.stdout', io.StringIO()):
            menu._main()
            callback = view.call_args.kwargs['settings']
            with self.assertRaises(ValueError):
                callback('settings-save', {'timezone_offset': 100, 'usd_to_cny': 7, 'check_updates': True})
            self.assertFalse((self.home/'report-settings.json').exists())
            callback('settings-save', {'timezone_offset': 9, 'usd_to_cny': 7, 'check_updates': True})
            self.assertEqual(callback('settings-get', {})['timezone_offset'], 9)
            with self.assertRaises(ValueError):
                callback('backup-restore', {'name': 'not-a-backup', 'confirm': 'RESTORE'})
            with self.assertRaises(ValueError):
                callback('backup-restore', {'name': 'not-a-backup'})

    def test_web_update_requires_confirmation_and_blocks_further_operations(self):
        core.atomic_json(self.home/'menu-config.json', {'device_name': 'local', 'check_updates': False})
        with patch.object(core, 'DEFAULT_LEDGER', self.ledger), patch('opencode_usage.menu.identity', return_value='local'), patch('opencode_usage.menu.prompt', side_effect=['v', '0']), patch('opencode_usage.actions.view_report') as view, patch('opencode_usage.menu.update.install', return_value=True) as install, patch('sys.stdout', io.StringIO()):
            menu._main()
            callback = view.call_args.kwargs['settings']
            with self.assertRaises(ValueError):
                callback('install-update', {})
            install.assert_not_called()
            for old_mode in ('overwrite', 'archive'):
                with self.assertRaisesRegex(ValueError, '旧版更新选项'):
                    callback('install-update', {'confirm': True, 'mode': old_mode})
            install.assert_not_called()
            with patch.object(menu.update, 'check', return_value=menu.update.UP_TO_DATE), \
                 patch.object(menu.safety, 'backup') as backup:
                self.assertEqual(callback('install-update', {'confirm': True})['message'], menu.update.UP_TO_DATE)
                install.assert_not_called()
                backup.assert_not_called()
            with patch.object(menu.update, 'check', return_value='发现新版本 99.0.0'):
                callback('install-update', {'confirm': True})
            install.assert_called_once_with(self.home)
            self.assertFalse(view.call_args.kwargs['active']())
            with self.assertRaises(ValueError):
                callback('settings-get', {})

    def test_backup_help_explains_portable_data(self):
        from opencode_usage.help import ADVANCED
        text = ' '.join(ADVANCED['3'][1])
        for term in ('ledger.db', '价格文件', 'report-settings.json', '独立身份', '压缩新台账备份',
                     '旧版 OCU 无法恢复压缩备份', '不转换已有 .db 备份', '保留份数轮换'):
            self.assertIn(term, text)

    def test_web_price_file_selection_and_offline_recovery(self):
        core.atomic_json(self.home/'menu-config.json', {'device_name': 'local', 'check_updates': False})
        shared = self.home/'shared-prices.json'
        core.atomic_json(shared, [])
        with patch.object(core, 'DEFAULT_LEDGER', self.ledger), patch('opencode_usage.menu.identity', return_value='local'), patch('opencode_usage.menu.prompt', side_effect=['v', '0']), patch('opencode_usage.actions.view_report') as view, patch('sys.stdout', io.StringIO()):
            menu._main()
            callback = view.call_args.kwargs['settings']
            callback('price-file-save', {'path': str(shared)})
            self.assertEqual(callback('settings-get', {})['active_price_file'], str(shared.resolve()))
            callback('price-file-save', {'path': str(shared)})
            shared.unlink()
            self.assertEqual(callback('settings-get', {})['active_price_file'], str(shared.resolve()))
            with self.assertRaises(ValueError):
                callback('price-file-save', {'path': ''})
            callback('price-file-save', {'path': '', 'confirm_local': 'LOCAL'})
            self.assertEqual(callback('settings-get', {})['active_price_file'], '')

    def test_web_import_and_restore_use_temporary_data(self):
        core.atomic_json(self.home/'menu-config.json', {'device_name': 'local', 'check_updates': False})
        core.store([self.row], self.ledger)
        snapshot = self.home/'external.snapshot.json'
        core.export(self.ledger, 'local', snapshot, 'local')
        with patch.object(core, 'DEFAULT_LEDGER', self.ledger), patch('opencode_usage.menu.identity', return_value='local'), patch('opencode_usage.menu.prompt', side_effect=['v', '0']), patch('opencode_usage.actions.view_report') as view, patch('sys.stdout', io.StringIO()):
            menu._main()
            callback = view.call_args.kwargs['settings']
            preview = callback('import-preview', {'path': str(snapshot)})
            with self.assertRaises(ValueError):
                callback('import-confirm', {'path': str(snapshot), 'digest': 'incorrect'})
            result = callback('import-confirm', {'path': str(snapshot), 'digest': preview['digest']})
            self.assertIn('导入完成', result['message'])
            self.assertTrue(snapshot.exists())
            created = callback('backup-create', {})
            self.assertIn('备份已保存', created['message'])
            name = callback('backup-list', {})['backups'][0]
            with patch('opencode_usage.actions.show_report', return_value={}):
                self.assertIn('台账已恢复', callback('backup-restore', {'name': name, 'confirm': 'RESTORE'})['message'])

    def test_web_workspace_migration_uses_isolated_pointer(self):
        from tempfile import TemporaryDirectory
        core.atomic_json(self.home/'menu-config.json', {'device_name': 'local', 'check_updates': False})
        core.store([self.row], self.ledger)
        with TemporaryDirectory() as folder, patch.object(core, 'DEFAULT_LEDGER', self.ledger), patch('opencode_usage.menu.identity', return_value='local'), patch('opencode_usage.menu.prompt', side_effect=['v', '0']), patch('opencode_usage.actions.view_report') as view, patch('opencode_usage.workspace.pointer', return_value=Path(folder)/'workspace.json'), patch('sys.stdout', io.StringIO()):
            menu._main()
            callback = view.call_args.kwargs['settings']
            destination = Path(folder)/'migrated'
            with self.assertRaises(ValueError):
                callback('migrate-workspace', {'path': str(destination)})
            self.assertFalse(destination.exists())
            callback('migrate-workspace', {'path': str(destination), 'confirm': True})
            self.assertTrue((destination/'ledger.db').is_file())
            self.assertTrue(self.ledger.is_file())
            self.assertFalse(view.call_args.kwargs['active']())

    def test_csv_only_export_does_not_replace_reports_or_refresh_implicitly(self):
        from opencode_usage import actions
        core.store([self.row], self.ledger)
        with patch.object(core, 'DEFAULT_LEDGER', self.ledger), patch('sys.stdout', io.StringIO()):
            actions.show_report('local', [], open_report=False)
            page = self.home/'reports/report.html'
            before = page.read_bytes()
            actions.export_csv(self.home)
            csv = self.home/'reports/total.csv'
            self.assertTrue(csv.exists())
            self.assertEqual(page.read_bytes(), before)
            csv.write_bytes(b'user CSV')
            actions.show_report('local', [], open_report=False)
            self.assertEqual(csv.read_bytes(), b'user CSV')

    def test_export_filename_keeps_device_and_portable_timestamp(self):
        from opencode_usage.actions import export_filename
        self.assertRegex(export_filename('我的电脑: Y7000/Win'), r'^usage-我的电脑_ Y7000_Win-\d{8}-\d{6}\.snapshot\.json\.gz$')

    def test_export_retention_requires_success_and_preserves_named_archives(self):
        from opencode_usage.actions import auto_export
        core.store([self.row], self.ledger)
        folder = (self.home/'exports').resolve()
        config = {'device_name': 'local', 'compress_exports': False}
        with patch('opencode_usage.actions.notice'):
            old = Path(auto_export(self.home, self.ledger, 'local', config)['export'])
            saved = old.read_bytes()
            archive = folder/'archive.snapshot.json'
            archive.write_bytes(saved)
            legacy = folder/'usage-local-20261113-163025.snapshot.json'
            legacy.write_bytes(saved)  # Older auto-named snapshot, not in the receipt anymore.
            config['compress_exports'] = True
            core.store([dict(self.row, input=self.row['input']+1)], self.ledger)
            write = core.atomic_json
            def fail_receipt(path, data, **kwargs):
                if path.name == 'menu-config.json':
                    raise OSError('disk full')
                write(path, data, **kwargs)
            with patch.object(core, 'atomic_json', side_effect=fail_receipt), self.assertRaises(OSError):
                auto_export(self.home, self.ledger, 'local', config)
            self.assertEqual(old.read_bytes(), saved)
            self.assertEqual(legacy.read_bytes(), saved)
            self.assertEqual(config['last_auto_export']['path'], str(old))
            latest = Path(auto_export(self.home, self.ledger, 'local', config)['export'])
        self.assertEqual(set(folder.iterdir()), {latest, archive})
        self.assertEqual(archive.read_bytes(), saved)
        self.assertEqual(core.read_snapshot(latest)['records'][0]['input'], self.row['input']+1)

    def test_reused_export_cleans_verified_history_only(self):
        from opencode_usage.actions import auto_export
        core.store([self.row], self.ledger)
        config = {'device_name': 'local'}
        with patch('opencode_usage.actions.notice'):
            latest = Path(auto_export(self.home, self.ledger, 'local', config)['export'])
            before = latest.read_bytes(), latest.stat().st_mtime_ns
            folder, data = latest.parent, core.read_snapshot(latest)
            old = dict(data, exported_at='2020-01-01T00:00:00+00:00')
            for ext in ('.json', '.json.gz'):
                core.atomic_json(folder/('usage-local-20200101-000000.snapshot'+ext), old, compress=ext.endswith('.gz'))
            other = folder/'usage-local-20200101-000001.snapshot.json'
            foreign = dict(old, device='other-device')
            core.atomic_json(other, dict(foreign, content_hash=core.content_hash(foreign)))
            damaged = folder/'usage-local-20200101-000002.snapshot.json'
            core.atomic_json(damaged, dict(old, content_hash='wrong'))
            future = folder/'usage-local-20990101-000000.snapshot.json'
            core.atomic_json(future, dict(data, exported_at='2099-01-01T00:00:00+00:00'))
            result = auto_export(self.home, self.ledger, 'local', config)
        self.assertTrue(result['export_reused'])
        self.assertEqual((latest.read_bytes(), latest.stat().st_mtime_ns), before)
        self.assertEqual(set(folder.iterdir()), {latest, other, damaged, future})

    def test_export_retention_does_not_follow_links(self):
        import os
        from opencode_usage.actions import auto_export
        core.store([self.row], self.ledger)
        config = {'device_name': 'local', 'compress_exports': False}
        with patch('opencode_usage.actions.notice'):
            latest = Path(auto_export(self.home, self.ledger, 'local', config)['export'])
            archive = self.home/'archive.json'
            archive.write_bytes(latest.read_bytes())
            linked = latest.parent/'usage-local-20200101-000000.snapshot.json'
            alias = latest.parent/'usage-local-20200101-000001.snapshot.json'
            try:
                os.link(archive, linked)
                alias.symlink_to(archive)
            except OSError as exc:
                self.skipTest(f'Links unavailable: {exc}')
            auto_export(self.home, self.ledger, 'local', config)
            self.assertTrue(alias.is_symlink())
            self.assertTrue(linked.samefile(archive))
            # A redirected managed folder must not grant permission to clean its target.
            elsewhere = self.home/'elsewhere'
            latest.parent.rename(elsewhere)
            latest.parent.symlink_to(elsewhere, target_is_directory=True)
            core.store([dict(self.row, input=99)], self.ledger)
            auto_export(self.home, self.ledger, 'local', config)
            self.assertTrue((elsewhere/latest.name).is_file())

    def test_replaced_latest_is_not_used_to_authorize_cleanup(self):
        from opencode_usage import actions
        core.store([self.row], self.ledger)
        config = {'device_name': 'local', 'compress_exports': False}
        with patch.object(actions, 'notice'):
            latest = Path(actions.auto_export(self.home, self.ledger, 'local', config)['export'])
            old = latest.parent/'usage-local-20200101-000000.snapshot.json'
            old.write_bytes(latest.read_bytes())
            verify = actions._export_version
            def replace_after_read(path, device):
                info = verify(path, device)
                if path == old:
                    latest.write_bytes(b'cloud conflict')
                return info
            with patch.object(actions, '_export_version', side_effect=replace_after_read), self.assertRaisesRegex(ValueError, '发生变化'):
                actions.auto_export(self.home, self.ledger, 'local', config)
        self.assertTrue(old.is_file())

    def test_safe_cleanup_only_removes_obsolete_report_after_success(self):
        from opencode_usage import actions
        core.store([self.row], self.ledger)
        reports = self.home/'reports'
        obsolete = reports/'total.snapshot.json'
        core.export(self.ledger, 'local', obsolete)
        personal = reports/'personal.json'
        personal.write_text('keep', encoding='utf-8')
        before = obsolete.read_bytes()
        with patch.object(core, 'DEFAULT_LEDGER', self.ledger), patch('sys.stdout', io.StringIO()):
            with patch('opencode_usage.dashboard.render', side_effect=OSError('disk full')):
                self.assertIsNone(actions.show_report('local', open_report=False))
            self.assertEqual(obsolete.read_bytes(), before)
            self.assertIsNotNone(actions.show_report('local', [], open_report=False))
            self.assertFalse(obsolete.exists())
            self.assertEqual(personal.read_text(encoding='utf-8'), 'keep')
            obsolete.write_text('unknown', encoding='utf-8')
            actions.show_report('local', [], open_report=False)
            self.assertEqual(obsolete.read_text(encoding='utf-8'), 'unknown')

    def test_state_migration_preserves_bytes_and_user_files(self):
        files = {'sync-state.json': b'{"devices":{}}', 'sync.log': b'old log\r\n',
                 'last-sync.json': b'{"ok":true}'}
        for name, data in files.items():
            (self.home/name).write_bytes(data)
        personal = self.home/'menu-config.before-test.json'
        personal.write_bytes(b'personal')
        core.store([self.row], self.ledger)
        ledger = self.ledger.read_bytes()
        self.assertEqual(state_path(self.home, 'sync.log'), self.home/'sync.log')
        organize_state(self.home)
        organize_state(self.home)
        for name, data in files.items():
            self.assertFalse((self.home/name).exists())
            self.assertEqual(state_path(self.home, name).read_bytes(), data)
        self.assertEqual(personal.read_bytes(), b'personal')
        self.assertEqual(self.ledger.read_bytes(), ledger)

    def test_identical_legacy_state_archived(self):
        (self.home/'.state').mkdir()
        (self.home/'last-sync.json').write_bytes(b'same')
        (self.home/'.state/last-sync.json').write_bytes(b'same')
        organize_state(self.home)
        organize_state(self.home)
        backup, = (self.home/'backups/legacy-files').glob('last-sync.json.*.bak')
        self.assertEqual(backup.read_bytes(), b'same')
        self.assertEqual((self.home/'.state/last-sync.json').read_bytes(), b'same')
        self.assertFalse((self.home/'last-sync.json').exists())

    def test_state_migration_preflights_conflicts_without_overwriting(self):
        (self.home/'last-sync.json').write_bytes(b'legacy')
        (self.home/'sync.log').write_bytes(b'log')
        folder = self.home/'.state'
        folder.mkdir()
        (folder/'last-sync.json').write_bytes(b'new')
        with self.assertRaisesRegex(ValueError, '冲突'):
            organize_state(self.home)
        self.assertEqual((self.home/'last-sync.json').read_bytes(), b'legacy')
        self.assertEqual((folder/'last-sync.json').read_bytes(), b'new')
        self.assertTrue((self.home/'sync.log').exists())
        with self.assertRaisesRegex(ValueError, '冲突'):
            state_path(self.home, 'last-sync.json')

    def test_empty_startup_does_not_create_unused_directories(self):
        core.atomic_json(self.home/'menu-config.json', {'device_name': 'local', 'check_updates': False})
        with patch.object(core, 'DEFAULT_LEDGER', self.ledger), patch('opencode_usage.menu.identity', return_value='local'), patch('opencode_usage.menu.prompt', return_value='0'), patch('sys.stdout', io.StringIO()):
            menu.main()
        for folder in ('imports', 'exports', 'reports'):
            self.assertFalse((self.home/folder).exists())
        self.assertTrue((self.home/'.state/deepseek-price-migration.json').is_file())

    def test_configuration_is_shared_and_rejects_non_objects(self):
        from opencode_usage import automation, interaction
        self.assertIs(automation.configuration, interaction.configuration)
        self.assertIs(menu.configuration, interaction.configuration)
        core.atomic_json(self.home/'menu-config.json', [])
        with self.assertRaisesRegex(ValueError, 'JSON 对象'):
            interaction.configuration(self.home)
        core.atomic_json(self.home/'menu-config.json', {'db': '~/source.db', 'exchange': '~/exchange'})
        config = interaction.configuration(self.home)
        self.assertEqual(config['db'], str(Path.home()/'source.db'))
        self.assertEqual(config['exchange'], str(Path.home()/'exchange'))

    def test_atomic_json_preserves_original_on_invalid_payload(self):
        path = self.home/'config.json'
        core.atomic_json(path, {'name': '中文'})
        before = path.read_bytes()
        for value in (float('nan'), object()):
            with self.assertRaises((ValueError, TypeError)):
                core.atomic_json(path, {'value': value})
            self.assertEqual(path.read_bytes(), before)
        self.assertEqual(list(self.home.glob('.config.json-*')), [])
        self.assertEqual(json.loads(before), {'name': '中文'})

    def test_shared_comparison_agrees_with_preview_and_merge(self):
        from opencode_usage.actions import preview
        from opencode_usage.sync import merge_snapshot
        core.store([self.row], self.ledger)
        snapshot = dict(version=2, device='remote', records=[self.row])
        old = tuple(self.row[k] for k in core.FIELDS[1:])
        for key, row in (('same', self.row), ('updated', dict(self.row, output=self.row['output']+1)),
                         ('updated', dict(self.row, created_ms=self.row['created_ms']+1)),
                         ('conflicts', dict(self.row, model='different'))):
            self.assertEqual(core.compare(row, old), key)
            data = dict(snapshot, records=[row])
            self.assertEqual(preview(data, self.ledger)[key], 1)
            if key == 'conflicts':
                with self.assertRaises(ValueError):
                    merge_snapshot(data, self.ledger)
            else:
                self.assertEqual(merge_snapshot(data, self.ledger)[key], 1)

    def test_retry_timestamp_is_mutable_but_keeps_high_water(self):
        from opencode_usage.sync import merge_snapshot
        core.store([self.row], self.ledger)
        newer = dict(self.row, created_ms=2000, input=8)
        snapshot = dict(version=2, device='remote', records=[newer])
        self.assertEqual(merge_snapshot(snapshot, self.ledger)['updated'], 1)
        older = dict(self.row, created_ms=1500, output=4)
        snapshot['records'] = [older]
        self.assertEqual(merge_snapshot(snapshot, self.ledger)['updated'], 1)
        with closing(core.readonly(self.ledger)) as db:
            self.assertEqual(db.execute('SELECT created_ms,input,output FROM usage').fetchone(), (2000, 8, 4))

    def test_unchanged_refresh_omits_zero_counts_and_repeated_paths(self):
        from opencode_usage.automation import refresh
        core.store([self.row], self.ledger)
        config = {'device_name': 'local'}
        core.atomic_json(self.home/'menu-config.json', config)
        with patch.object(core, 'DEFAULT_LEDGER', self.ledger), patch('opencode_usage.automation.discover', return_value=None), patch('sys.stdout', io.StringIO()) as output:
            result = refresh(config, 'local', self.home, open_report=False)
        self.assertFalse(result['ok'])
        text = output.getvalue()
        self.assertIn('本机无新增', text)
        self.assertNotIn('更新 0', text)
        self.assertNotIn('失败 0', text)
        self.assertNotIn('HTML  ', text)
        self.assertFalse((self.home/'reports/total.csv').exists())
        self.assertFalse((self.home/'reports/reference-costs.csv').exists())

    def test_settings_are_one_option_per_line(self):
        with patch('opencode_usage.menu.prompt', return_value='0'), patch('sys.stdout', io.StringIO()) as output:
            menu.settings_menu(self.home, {'device_name': 'local'}, 'local')
        lines = output.getvalue().splitlines()
        self.assertEqual(sum('[1]' in line for line in lines), 1)
        self.assertTrue(any('[5] 高级' in line for line in lines))
        self.assertFalse(any('[9]' in line for line in lines))
        self.assertFalse(any('[1]' in line and '[2]' in line for line in lines))

    def test_preview_uses_report_timezone(self):
        from opencode_usage.actions import preview
        core.atomic_json(self.home/'report-settings.json', {'timezone_offset': -8})
        info = preview(dict(version=2, device='remote', records=[self.row]), self.ledger)
        self.assertEqual(info['start'], '1969-12-31')

    def test_shared_refresh_requests_input_only_through_callback(self):
        from opencode_usage.automation import refresh
        with patch.object(core, 'DEFAULT_LEDGER', self.ledger), patch('opencode_usage.automation.discover', return_value=None), patch('builtins.input', side_effect=AssertionError('must not prompt')), patch('sys.stdout', io.StringIO()):
            requested = []
            def request(kind, value):
                requested.append(kind)
                return self.home/'missing.db'
            result = refresh({'device_name': 'local'}, 'local', self.home, request_input=request, open_report=False)
        self.assertEqual(requested, ['source'])
        self.assertFalse(result['ok'])
        self.assertFalse(self.ledger.exists())

    def test_panel_summary_only_shows_actionable_warnings(self):
        from opencode_usage.actions import summary
        core.atomic_json(self.home/'report-status.json', dict(at='11/13 15:11', records=5984, tokens=610700000, devices=3, failures=0))
        text = summary(self.home)
        self.assertEqual(text, '报告 11/13 15:11 · 5,984 条 · 610.7M token')
        core.atomic_json(self.home/'report-status.json', dict(at='11/13 15:11', records=5984, tokens=610700000, failures=2))
        self.assertIn('\n注意：2 份导入失败', summary(self.home))

    def test_preferences_modify_only_selected_item(self):
        config = {'device_name': 'local'}
        with patch('opencode_usage.menu.prompt', side_effect=['1', '0']), patch('sys.stdout', io.StringIO()):
            menu.preferences(self.home, config)
        self.assertFalse(config['check_updates'])
        self.assertNotIn('backup_keep', config)
        self.assertNotIn('sync_metadata', config)
        self.assertNotIn('relay_history', config)
        self.assertEqual(json.loads((self.home/'menu-config.json').read_text(encoding='utf-8')), config)

    def test_settings_path_error_allows_retry_without_exiting(self):
        config = {'device_name': 'local'}
        valid = self.home/'source.db'
        valid.touch()
        with patch('opencode_usage.menu.prompt', side_effect=['5', '1', str(self.home/'missing.db'), '1', str(valid), '0', '0']), patch('sys.stdout', io.StringIO()) as output:
            self.assertFalse(menu.settings_menu(self.home, config, 'local'))
        self.assertEqual(config['db'], str(valid.resolve()))
        self.assertIn('可修正后重试', output.getvalue())

    def test_diagnostics_shows_summary_instead_of_raw_json(self):
        checks = {'checks': [{'name': 'source', 'ok': False}, {'name': 'ledger', 'ok': True}]}
        with patch('opencode_usage.automation.diagnose', return_value=checks), patch('opencode_usage.menu.prompt', return_value='n'), patch('sys.stdout', io.StringIO()) as output:
            menu.diagnostics(self.home, {})
        self.assertIn('本机数据库：异常', output.getvalue())
        self.assertIn('历史台账：正常', output.getvalue())
        self.assertNotIn('"checks"', output.getvalue())

    def test_diagnostics_reports_storage_and_distinguishes_free_pages(self):
        scale = {'ledger_bytes': 2 * 1024**2, 'ledger_free_bytes': 4096,
                 'backup_count': 2, 'backup_bytes': 1024**3}
        with patch('opencode_usage.automation.diagnose', return_value={'checks': [], 'scale': scale}), \
                patch.object(menu, 'prompt', return_value='n'), patch('sys.stdout', io.StringIO()) as output:
            menu.diagnostics(self.home, {})
        text = output.getvalue()
        self.assertIn('台账文件大小：2.0 MiB', text)
        self.assertIn('SQLite 空闲整页：4.0 KiB', text)
        self.assertIn('不代表可回收空间总量', text)
        self.assertIn('台账备份：2 份 · 1.0 GiB', text)

    def test_diagnostics_does_not_confuse_unavailable_storage_with_zero(self):
        scale = {'ledger_bytes': None, 'ledger_free_bytes': None, 'backup_count': 0, 'backup_bytes': 0}
        with patch('opencode_usage.automation.diagnose', return_value={'checks': [], 'scale': scale}), \
                patch.object(menu, 'prompt', return_value='n'), patch('sys.stdout', io.StringIO()) as output:
            menu.diagnostics(self.home, {})
        self.assertNotIn('SQLite 空闲整页', output.getvalue())
        self.assertNotIn('台账文件大小', output.getvalue())
        self.assertIn('台账备份：0 份 · 0 字节', output.getvalue())

    def test_cli_report_reads_once_and_merges_metadata_by_version_in_either_order(self):
        from opencode_usage.dashboard import metadata_schema
        core.store([self.row], self.ledger)
        with closing(core.connect(self.ledger)) as db, db:
            metadata_schema(db)
            db.execute("INSERT INTO session_meta(session_id,title,project,time_updated) VALUES ('s','new','/new',200)")
        new, old = self.home/'new.json', self.home/'old.json'
        core.export(self.ledger, 'remote', new, include_metadata=True)
        data = core.read_snapshot(new)
        data['sessions'][0].update(title='old', project='/old', time_updated=100)
        data['content_hash'] = core.content_hash(data)
        core.atomic_json(old, data)
        seen = []
        def render(ledger, dest, **kwargs):
            with closing(core.readonly(ledger)) as db:
                seen.append(db.execute('SELECT title,project,time_updated FROM session_meta').fetchone())
        for paths in ([new, old], [old, new]):
            with patch.object(core, 'read_snapshot', wraps=core.read_snapshot) as read, patch('opencode_usage.dashboard.render', side_effect=render):
                self.assertEqual(core.report(paths, self.home/'report.html'), (1, []))
                self.assertEqual(read.call_count, 2)
        self.assertEqual(seen, [('new', '/new', 200)]*2)

    def test_automatic_sync_reports_metadata_only_changes_and_retains_bad_input(self):
        from opencode_usage.dashboard import metadata_schema
        core.store([self.row], self.ledger)
        remote = self.home/'remote.db'
        core.store([self.row], remote)
        with closing(core.connect(remote)) as db, db:
            metadata_schema(db)
            db.execute("INSERT INTO session_meta(session_id,title,project,time_updated) VALUES ('s','Title','/project',200)")
        inbox = self.home/'imports'
        inbox.mkdir()
        good, bad = inbox/'good.snapshot.json', inbox/'bad.snapshot.json'
        core.export(remote, 'remote', good, include_metadata=True)
        bad.write_text('{}', encoding='utf-8')
        config = {'db': str(self.home/'missing.db'), 'device_name': 'local'}
        with patch.object(core, 'DEFAULT_LEDGER', self.ledger), patch('opencode_usage.menu.prompt', side_effect=AssertionError('must not prompt')), patch('sys.stdout', io.StringIO()) as output:
            result = menu.refresh(config, 'local', self.home, interactive=False, open_report=False)
        self.assertEqual(result['imported']['added'], 0)
        self.assertEqual(result['imported']['updated'], 0)
        self.assertEqual(result['imported']['metadata_updated'], 1)
        self.assertEqual(result['imported']['failed'], 1)
        self.assertIn('会话信息补齐/更新 1 个', output.getvalue())
        saved = json.loads(state_path(self.home, 'last-sync.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['imported'], result['imported'])
        self.assertFalse(good.exists())
        self.assertTrue(bad.exists())

    def test_settings_stay_open_and_refresh_needs_no_extra_prompt(self):
        core.atomic_json(self.home/'menu-config.json', {'device_name': 'local', 'check_updates': False})
        # Enter settings, inspect report settings, return, refresh, quit.
        with patch.object(core, 'DEFAULT_LEDGER', self.ledger), patch('opencode_usage.menu.identity', return_value='local'), patch('opencode_usage.menu.prompt', side_effect=['4', '3', '0', '0', '1', '0']) as ask, patch('opencode_usage.menu.refresh') as refresh, patch('opencode_usage.menu.menu') as main_menu, patch('opencode_usage.actions.open_directory'), patch('sys.stdout', io.StringIO()):
            menu._main()
        self.assertEqual(ask.call_count, 6)
        self.assertEqual(main_menu.call_count, 3)
        refresh.assert_called_once()

    def test_batch_reads_each_path_once_and_counts_actual_metadata_changes(self):
        from opencode_usage.dashboard import metadata_schema
        remote = self.home/'remote.db'
        core.store([self.row], remote)
        with closing(core.connect(remote)) as db, db:
            metadata_schema(db)
            db.execute("INSERT INTO session_meta(session_id,title,project,time_updated) VALUES ('s','Title','/project',200)")
        source = self.home/'complete.snapshot.json'
        core.export(remote, 'remote', source, include_metadata=True)
        core.store([self.row], self.ledger)
        with patch.object(core, 'DEFAULT_LEDGER', self.ledger), patch.object(core, 'read_snapshot', wraps=core.read_snapshot) as read, patch('opencode_usage.menu.prompt', return_value='y') as ask, patch('sys.stdout', io.StringIO()):
            result = menu.merge_files([source, source.parent/'.'/source.name], self.home, {})
        self.assertEqual((result['added'], result['same'], result['metadata_updated']), (0, 1, 1))
        read.assert_called_once()
        ask.assert_called_once()
        with patch.object(core, 'DEFAULT_LEDGER', self.ledger), patch('opencode_usage.menu.prompt', return_value='y'), patch('sys.stdout', io.StringIO()):
            result = menu.merge_files([source], self.home, {})
        self.assertEqual(result['metadata_updated'], 0)

    def test_manual_accept_without_digest_keeps_original_hash_checks(self):
        from opencode_usage.sync import accept
        core.store([self.row], self.ledger)
        source = self.home/'external.json'
        core.export(self.ledger, 'remote', source)
        data = core.read_snapshot(source)
        with patch.object(core, 'content_hash', wraps=core.content_hash) as hashed:
            result = accept(self.home, source, data, self.ledger)
        self.assertEqual(result['same'], 1)
        self.assertEqual(hashed.call_count, 3)  # Declaration, archive name, and receipt.

    def test_failed_receipt_preserves_retry_input_and_external_source(self):
        from opencode_usage.sync import accept
        source = self.home/'external.json'
        core.store([self.row], self.ledger)
        core.export(self.ledger, 'remote', source)
        data = core.read_snapshot(source)
        with patch('opencode_usage.sync.receive', side_effect=OSError('receipt failed')):
            with self.assertRaises(OSError):
                accept(self.home, source, data, self.ledger)
        self.assertTrue(source.exists())
        self.assertEqual(len(list((self.home/'.state/inbox').glob('*.snapshot.json'))), 1)
        result = accept(self.home, source, data, self.ledger)
        self.assertEqual(result['same'], 1)
        self.assertFalse(list((self.home/'.state/inbox').glob('*.snapshot.json')))

    def test_validation_precedes_any_ledger_write(self):
        source = self.home/'invalid.json'
        core.atomic_json(source, dict(format='ocusage-snapshot', version=2, device='remote',
            records=[self.row], sources={'m': [{'id': '', 'name': 'bad'}]}))
        with self.assertRaises(ValueError):
            menu.import_snapshot(source, self.ledger)
        self.assertFalse(self.ledger.exists())

    def test_manual_export_defaults_complete_and_usage_only_is_explicit(self):
        with patch('opencode_usage.menu.prompt', return_value=''), patch('sys.stdout', io.StringIO()):
            self.assertTrue(menu.export_mode())
        with patch('opencode_usage.menu.prompt', return_value='2'), patch('sys.stdout', io.StringIO()):
            self.assertFalse(menu.export_mode())
        with patch('opencode_usage.menu.prompt', return_value='0'), patch('sys.stdout', io.StringIO()):
            self.assertIsNone(menu.export_mode())

    def test_cli_complete_export_then_usage_only_preserves_metadata_on_merge(self):
        from opencode_usage.dashboard import metadata_schema
        from opencode_usage.actions import export_summary
        import subprocess
        import sys
        core.store([self.row], self.ledger, {'m': [{'id':'mac','name':'Mac'}]})
        with closing(core.connect(self.ledger)) as db, db:
            metadata_schema(db)
            db.execute("INSERT INTO session_meta(session_id,title,project,time_updated) VALUES ('s','Title','/project',200)")
        complete, private = self.home/'complete.json', self.home/'private.json'
        command = [sys.executable,'-m','opencode_usage','export','--ledger',str(self.ledger),'--device','mac']
        subprocess.run(command+['--output',str(complete)], check=True, capture_output=True)
        subprocess.run(command+['--output',str(private),'--usage-only'], check=True, capture_output=True)
        self.assertEqual(json.loads(complete.read_text(encoding='utf-8'))['sessions'][0]['title'], 'Title')
        self.assertEqual(json.loads(private.read_text(encoding='utf-8'))['sessions'], [])
        self.assertIn('标题 1/1', export_summary(complete))
        target = self.home/'target.db'
        menu.import_snapshot(private,target)
        self.assertEqual(menu.import_snapshot(complete,target), 0)
        menu.import_snapshot(private,target)
        with closing(core.readonly(target)) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM usage').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT title,project,time_updated FROM session_meta').fetchone(),('Title','/project',200))

    def test_usage_and_metadata_import_roll_back_together(self):
        from opencode_usage.dashboard import metadata_schema
        core.store([], self.ledger)
        with closing(core.connect(self.ledger)) as db, db:
            metadata_schema(db)
            db.execute("CREATE TRIGGER reject_meta BEFORE INSERT ON session_meta BEGIN SELECT RAISE(ABORT,'metadata rejected'); END")
        remote = self.home/'remote.db'
        core.store([self.row], remote)
        with closing(core.connect(remote)) as db, db:
            metadata_schema(db)
            db.execute("INSERT INTO session_meta(session_id,title) VALUES ('s','title')")
        path = self.home/'snapshot.json'
        core.export(remote, 'remote', path, include_metadata=True)
        with self.assertRaises(sqlite3.Error):
            menu.import_snapshot(path, self.ledger)
        with closing(core.readonly(self.ledger)) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM usage').fetchone()[0], 0)

    def test_metadata_versions_and_privacy_scope(self):
        from opencode_usage.dashboard import metadata_schema
        core.store([self.row], self.ledger, {'m': [{'id': 'local', 'name': 'Local'}]})
        with closing(core.connect(self.ledger)) as db, db:
            metadata_schema(db)
            db.execute("INSERT INTO session_meta(session_id,title,project,time_updated) VALUES ('s','new','/new',200)")
            db.execute("INSERT INTO session_meta(session_id,title,project,time_updated) VALUES ('private','secret','/secret',300)")
        path = self.home/'snapshot.json'
        core.export(self.ledger, 'local', path, include_metadata=True, local_only=True)
        data = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual([s['session_id'] for s in data['sessions']], ['s'])
        target = self.home/'target.db'
        menu.import_snapshot(path, target)
        data['sessions'][0].update(title='old', project='/old', time_updated=100)
        data['content_hash'] = core.content_hash(data)
        core.atomic_json(path, data)
        menu.import_snapshot(path, target)
        with closing(core.readonly(target)) as db:
            self.assertEqual(db.execute('SELECT title,project FROM session_meta').fetchone(), ('new','/new'))
        data['sessions'][0].update(title='newest', project='', time_updated=400)
        data['content_hash'] = core.content_hash(data)
        core.atomic_json(path, data)
        menu.import_snapshot(path, target)
        with closing(core.readonly(target)) as db:
            self.assertEqual(db.execute('SELECT title,project FROM session_meta').fetchone(), ('newest','/new'))
        core.export(self.ledger, 'local', path)
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['sessions'], [])

    def test_heartbeat_keeps_unchanged_snapshot_and_updates_presence(self):
        from opencode_usage.sync import publish, receive, read_heartbeats, status, validate_exchange
        with tempfile.TemporaryDirectory() as folder:
            exchange = Path(folder)
            core.store([self.row], self.ledger, {'m': [{'id':'local','name':'Local'}]})
            config = {'exchange':str(exchange), 'device_name':'Local'}
            core.atomic_json(self.home/'collection-status.json', {'ok':True,'last_success':'2026-01-01T00:00:00+00:00'})
            publish(self.home, self.ledger, 'local', config)
            path = exchange/'local.snapshot.json'
            original = path.read_bytes()
            publish(self.home, self.ledger, 'local', config)
            self.assertEqual(original, path.read_bytes())
            receive(self.home, json.loads(path.read_text(encoding='utf-8')), path)
            read_heartbeats(self.home, exchange)
            entry = status(self.home)['devices']['local']
            self.assertFalse(entry['stale'])
            self.assertTrue(entry['collection_ok'])
        with self.assertRaises(ValueError):
            validate_exchange(self.home, self.home/'nested')

    def test_heartbeat_does_not_rewrite_unchanged_state(self):
        from opencode_usage.sync import read_heartbeats, receive
        with tempfile.TemporaryDirectory() as folder:
            exchange = Path(folder)
            core.store([self.row], self.ledger)
            source = exchange/'remote.snapshot.json'
            core.export(self.ledger, 'remote', source)
            data = core.read_snapshot(source)
            receive(self.home, data, source)
            core.atomic_json(exchange/'remote.status.json', dict(format='ocusage-status', version=1,
                device='remote', checked_at='2026-01-01T00:00:00+00:00',
                last_success='2026-01-01T00:00:00+00:00', collection_ok=True,
                content_hash=data['content_hash']))
            read_heartbeats(self.home, exchange)
            state_file = state_path(self.home, 'sync-state.json')
            saved = state_file.read_bytes()
            with patch.object(core, 'atomic_json', wraps=core.atomic_json) as written:
                read_heartbeats(self.home, exchange)
            written.assert_not_called()
            self.assertEqual(state_file.read_bytes(), saved)

    def test_heartbeat_ignores_symlinked_status(self):
        from opencode_usage.sync import read_heartbeats, receive
        with tempfile.TemporaryDirectory() as folder:
            exchange = Path(folder)/'exchange'
            exchange.mkdir()
            core.store([self.row], self.ledger)
            source = exchange/'remote.snapshot.json'
            core.export(self.ledger, 'remote', source)
            data = core.read_snapshot(source)
            receive(self.home, data, source)
            outside = Path(folder)/'outside.status.json'
            core.atomic_json(outside, dict(format='ocusage-status', version=1,
                device='remote', checked_at='2026-01-01T00:00:00+00:00', collection_ok=True,
                content_hash=data['content_hash']))
            (exchange/'linked.status.json').symlink_to(outside)
            read_heartbeats(self.home, exchange)
            self.assertNotIn('checked_at', json.loads(state_path(self.home, 'sync-state.json').read_text(encoding='utf-8'))['devices']['remote'])

    def test_diagnostics_allowlist_and_update_result(self):
        from opencode_usage.automation import diagnostic_bundle
        from opencode_usage.update import previous_result
        config = {'db':str(self.home/'secret-user.db')}
        path = diagnostic_bundle(self.home, config)
        text = path.read_text(encoding='utf-8')
        self.assertNotIn(str(self.home), text)
        self.assertNotIn('secret-user', text)
        stage = self.home/'update'
        stage.mkdir()
        (stage/'result.txt').write_text('0', encoding='utf-8')
        core.atomic_json(self.home/'pending-update.json', {'stage':str(stage)})
        with patch('sys.stdout', io.StringIO()) as output:
            previous_result(self.home)
        self.assertIn('成功', output.getvalue())
        self.assertFalse((self.home/'pending-update.json').exists())

    def test_batch_import_continues_after_invalid_file(self):
        remote = self.home/'remote.db'
        core.store([self.row], remote)
        good = self.home/'good.snapshot.json'
        core.export(remote, 'remote', good)
        bad = self.home/'bad.snapshot.json'
        bad.write_text('{}', encoding='utf-8')
        with patch.object(core,'DEFAULT_LEDGER',self.ledger), patch('opencode_usage.menu.prompt',return_value='y'), patch('sys.stdout',io.StringIO()):
            result = menu.merge_files([bad,good], self.home, {})
        self.assertEqual((result['failed'],result['added']), (1,1))
        self.assertTrue(good.exists())

    def test_modern_import_preserves_names_without_prompt_or_alias(self):
        core.store([self.row], self.ledger, {'m': [
            {'id': 'mac', 'name': 'Mac 原名'}, {'id': 'other', 'name': '其他设备'}]})
        snapshot = self.home/'modern.json'
        core.export(self.ledger, 'mac', snapshot, 'Mac 原名')
        data = json.loads(snapshot.read_text(encoding='utf-8'))
        config = {'device_aliases': {'mac': '过期别名'}}
        with patch('opencode_usage.menu.prompt', side_effect=AssertionError('must not ask')):
            name = menu.import_device_name(data, config)
        self.assertIsNone(name)
        target = self.home/'target.db'
        menu.import_snapshot(snapshot, target, name)
        with closing(sqlite3.connect(target)) as db:
            self.assertEqual(db.execute('SELECT device_id,device_name FROM message_sources ORDER BY device_id').fetchall(),
                             [('mac', 'Mac 原名'), ('other', '其他设备')])

    def test_legacy_import_explains_and_requests_source_name(self):
        config = {}
        with patch('opencode_usage.menu.prompt', return_value='旧电脑') as ask, patch('sys.stdout', io.StringIO()) as output:
            name = menu.import_device_name({'version': 1, 'device': 'old-id'}, config)
        self.assertEqual(name, '旧电脑')
        self.assertEqual(config['device_aliases'], {'old-id': '旧电脑'})
        self.assertIn('没有逐条设备来源', output.getvalue())
        ask.assert_called_once()

    def test_inbox_consumed_only_after_success_external_source_preserved(self):
        remote = self.home/'remote.db'
        core.store([self.row], remote)
        external = self.home/'external.snapshot.json'
        core.export(remote, 'remote', external)
        inbox = self.home/'imports'
        inbox.mkdir()
        pending = inbox/'pending.snapshot.json'
        pending.write_bytes(external.read_bytes())
        broken = inbox/'broken.snapshot.json'
        broken.write_text('{invalid', encoding='utf-8')
        config = {'db': str(self.home/'missing.db'), 'device_name': 'local'}
        with patch.object(core, 'DEFAULT_LEDGER', self.ledger), patch('sys.stdout', io.StringIO()):
            menu.refresh(config, 'local', self.home, interactive=False, open_report=False)
        self.assertFalse(pending.exists())
        self.assertTrue(broken.exists())
        self.assertTrue(external.exists())
        with closing(sqlite3.connect(self.ledger)) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM usage').fetchone()[0], 1)
        # An acknowledged duplicate dropped into the inbox is consumed as well.
        pending.write_bytes(external.read_bytes())
        with patch.object(core, 'DEFAULT_LEDGER', self.ledger), patch('sys.stdout', io.StringIO()):
            menu.refresh(config, 'local', self.home, interactive=False, open_report=False)
        self.assertFalse(pending.exists())
        self.assertTrue(external.exists())

    def test_invalid_snapshot_and_missing_price_are_not_silently_accepted(self):
        path = self.home/'bad.json'
        path.write_text('[]', encoding='utf-8')
        with self.assertRaises(ValueError):
            core.aggregate([path])
        from opencode_usage.dashboard import render
        core.store([dict(self.row, reasoning=4)], self.ledger)
        core.atomic_json(self.home/'report-settings.json', {'prices': [
            {'provider': 'p', 'model': 'model', 'effective_from': '1970-01-01', 'input': 1, 'output': 2}]})
        result = render(self.ledger, self.home/'price.html')
        self.assertTrue(result['rows'][0]['cost_missing'])

    def test_cli_report_keeps_conflict_warning(self):
        core.store([self.row], self.ledger)
        a,b = self.home/'a.json', self.home/'b.json'
        core.export(self.ledger, 'remote', a)
        data = json.loads(a.read_text(encoding='utf-8'))
        data['records'][0]['model'] = 'different-model'
        data['content_hash'] = core.content_hash(data)
        core.atomic_json(b, data)
        page = self.home/'conflicts.html'
        count, conflicts = core.report([a,b], page)
        self.assertEqual(count, 0)
        self.assertEqual(conflicts, ['m'])
        self.assertIn('消息冲突', page.with_suffix('.md').read_text(encoding='utf-8'))

    def test_dashboard_javascript_filters(self):
        import shutil
        import subprocess
        from opencode_usage.dashboard import render
        node = shutil.which('node')
        if not node:
            self.skipTest('Node.js is optional for dashboard smoke tests')
        core.store([self.row, dict(self.row, message_id='m2', provider='q', model='other'),
                    dict(self.row, message_id='m3', provider='q', model='model')],
                   self.ledger, {'m': [{'id': 'device-a', 'name': '测试设备'}]})
        page = self.home/'dashboard.html'
        render(self.ledger, page)
        import html
        self.assertIn('完整明细：' + html.escape(str(page.parent.resolve() / 'total.csv')), page.read_text(encoding='utf-8'))
        result = subprocess.run([node, str(Path(__file__).with_name('dashboard_smoke.cjs')), str(page)], capture_output=True, text=True, errors='replace')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_schedule_never_registers_and_refuses_overwrite(self):
        from opencode_usage.automation import schedule
        output = self.home/'task.xml'
        result = schedule(output)
        self.assertFalse(result['registered'])
        self.assertIn('opencode_usage', output.read_text(encoding='utf-8'))
        import os
        if os.name == 'nt':
            # Task Scheduler COM receives a Unicode BSTR, not UTF-8 bytes.
            self.assertNotIn('<?xml', output.read_text(encoding='utf-8'))
        with self.assertRaises(ValueError):
            schedule(output)

    def test_ledger_diff_uses_sql_and_respects_cumulative_high_water_marks(self):
        from opencode_usage.interaction import LedgerDiff
        core.store([self.row], self.ledger)
        with patch('opencode_usage.interaction.state', side_effect=AssertionError('full Python state load')), LedgerDiff(self.ledger) as diff:
            self.assertEqual(diff.changes(), (0, 0))
            core.store([dict(self.row, input=3)], self.ledger)
            self.assertEqual(diff.changes(), (0, 0))
            core.store([dict(self.row, input=8), dict(self.row, message_id='m2')], self.ledger)
            self.assertEqual(diff.changes(), (1, 1))
            diff.checkpoint()
            core.store([dict(self.row, input=2)], self.ledger)
            self.assertEqual(diff.changes(), (0, 0))
            self.assertEqual(diff.count(), 2)

    def test_refresh_counts_are_sql_based_and_high_water_safe(self):
        from opencode_usage.automation import refresh
        core.store([self.row], self.ledger)
        source = self.home / 'source.db'
        payload = {'role': 'assistant', 'providerID': 'p', 'modelID': 'model',
                   'tokens': {'input': 8, 'output': 2, 'cache': {}}, 'cost': 0,
                   'time': {'created': 1000}}
        with closing(sqlite3.connect(source)) as db, db:
            db.execute('CREATE TABLE message(id TEXT PRIMARY KEY, session_id TEXT, time_created INTEGER, data TEXT)')
            db.executemany('INSERT INTO message VALUES (?,?,?,?)', [
                ('m', 's', 1000, json.dumps(payload)),
                ('m2', 's2', 2000, json.dumps(dict(payload, tokens={'input': 1}))),
            ])
        imports = self.home / 'imports'
        imports.mkdir()
        core.atomic_json(imports / 'remote.snapshot.json', {
            'format': 'ocusage-snapshot', 'version': 2, 'device': 'remote',
            'records': [dict(self.row, input=3), dict(self.row, message_id='m3')],
        })
        config = {'device_name': 'local', 'db': str(source)}
        with patch.object(core, 'DEFAULT_LEDGER', self.ledger), \
             patch('opencode_usage.interaction.state', side_effect=AssertionError('full Python state load')), \
             patch('opencode_usage.actions.show_report', return_value={}), \
             patch('opencode_usage.reference_costs.refresh'), \
             patch('opencode_usage.prices.missing_models', return_value=[]), \
             patch('sys.stdout', io.StringIO()) as output:
            result = refresh(config, 'local', self.home, open_report=False)
        self.assertEqual((result['imported']['added'], result['imported']['updated']), (1, 0))
        self.assertEqual(result['records'], 3)
        text = output.getvalue()
        self.assertIn('本机新增 1 条', text)
        self.assertIn('本机用量更新 1 条', text)
        self.assertIn('导入新增 1 条', text)
        self.assertNotIn('导入用量更新', text)

    def test_diagnostics_return_structured_corrupt_ledger_failure(self):
        from opencode_usage.automation import diagnose, diagnostic_bundle
        self.ledger.write_bytes(b'not a sqlite database')
        (self.home / 'last-sync.json').write_text('{broken', encoding='utf-8')
        result = diagnose(self.home, {'db': str(self.home / 'missing.db')})
        ledger = next(check for check in result['checks'] if check['name'] == 'ledger')
        self.assertFalse(ledger['ok'])
        self.assertIn('error', ledger)
        path = diagnostic_bundle(self.home, {'db': str(self.home / 'missing.db')})
        self.assertTrue(path.is_file())

    def test_diagnostics_reject_directory_named_ledger(self):
        from opencode_usage.automation import diagnose
        source = self.home / 'source.db'
        core.store([self.row], source)
        self.ledger.mkdir()
        result = diagnose(self.home, {'db': str(source)})
        ledger = next(check for check in result['checks'] if check['name'] == 'ledger')
        self.assertFalse(result['ok'])
        self.assertFalse(ledger['ok'])
        self.assertIn('普通文件', ledger['error'])

    def test_identity_rejects_malformed_identity_and_owner_state(self):
        from opencode_usage.interaction import identity
        work = self.home / 'work'
        work.mkdir()
        identity_file = self.home / '.config/ocusage/identity.json'
        identity_file.parent.mkdir(parents=True)
        with patch('pathlib.Path.home', return_value=self.home):
            for content in ('[]', '{}', '{"id": ""}', '{broken'):
                identity_file.write_text(content, encoding='utf-8')
                with self.subTest(content=content), self.assertRaises(ValueError):
                    identity({}, work, lambda _: False)
            identity_file.write_text('{"id":"local"}', encoding='utf-8')
            (work / 'workspace-owner.json').write_text('[]', encoding='utf-8')
            with self.assertRaises(ValueError):
                identity({}, work, lambda _: False)
            with self.assertRaises(ValueError):
                identity({'device': 3}, work, lambda _: False)

    def test_workspace_migration_excludes_reserved_names_only_at_root_and_streams_hashes(self):
        from opencode_usage import workspace
        source = self.home / 'source'
        source.mkdir()
        core.store([self.row], source / 'ledger.db')
        nested = source / 'nested/ledger.db'
        nested.parent.mkdir()
        nested.write_bytes(b'nested user data')
        nested_lock = source / 'nested/.ocusage.lock'
        nested_lock.write_bytes(b'nested lock data')
        destination = self.home / 'moved'
        pointer = self.home / 'pointer.json'
        with patch.object(workspace, 'pointer', return_value=pointer), \
             patch.object(Path, 'read_bytes', side_effect=AssertionError('whole-file hash read')):
            workspace.migrate(source, destination)
        self.assertEqual((destination / 'nested/ledger.db').read_bytes(), b'nested user data')
        self.assertEqual((destination / 'nested/.ocusage.lock').read_bytes(), b'nested lock data')
        self.assertTrue((source / 'ledger.db').is_file())
        self.assertTrue((destination / 'ledger.db').is_file())
        self.assertEqual(json.loads(pointer.read_text(encoding='utf-8'))['workspace'], str(destination.resolve()))

    def test_workspace_pointer_failure_rolls_back_new_destination(self):
        from opencode_usage import workspace
        source = self.home / 'source'
        source.mkdir()
        (source / 'report.md').write_text('report', encoding='utf-8')
        destination = self.home / 'moved'
        pointer = self.home / 'pointer.json'
        pointer.write_text(json.dumps({'workspace': str(source)}), encoding='utf-8')
        before = pointer.read_bytes()
        with patch.object(workspace, 'pointer', return_value=pointer), \
             patch.object(workspace.os, 'replace', side_effect=OSError('pointer failed')):
            with self.assertRaises(OSError):
                workspace.migrate(source, destination)
        self.assertFalse(destination.exists())
        self.assertEqual(pointer.read_bytes(), before)

    def test_workspace_lock_rejects_symlink_and_non_regular_files(self):
        from opencode_usage.locking import workspace_lock
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            lock = home / '.ocusage.lock'
            lock.mkdir()
            with self.assertRaises(ValueError):
                with workspace_lock(home):
                    pass
            lock.rmdir()
            target = home / 'target'
            target.write_text('keep', encoding='utf-8')
            try:
                lock.symlink_to(target)
            except OSError:
                self.skipTest('symlinks unavailable')
            with self.assertRaises(ValueError):
                with workspace_lock(home):
                    pass
            self.assertEqual(target.read_text(encoding='utf-8'), 'keep')

    def test_workspace_lock_busy_has_dedicated_exception(self):
        from opencode_usage.locking import WorkspaceLockBusy, workspace_lock
        with workspace_lock(self.home):
            with self.assertRaises(WorkspaceLockBusy):
                with workspace_lock(self.home):
                    pass
        with workspace_lock(self.home):
            pass

    def test_shared_source_and_provider_validation_helpers(self):
        from opencode_usage.interaction import configured_providers, validate_source
        config = self.home / '.config/opencode/opencode.json'
        config.parent.mkdir(parents=True)
        with patch('pathlib.Path.home', return_value=self.home):
            config.write_text('[]', encoding='utf-8')
            self.assertEqual(configured_providers(), {})
            config.write_text('{"providers":{"p":{"name":"P"}}}', encoding='utf-8')
            self.assertEqual(configured_providers(), {'p': {'name': 'P'}})
        empty = self.home / 'empty.db'
        empty.touch()
        self.assertEqual(validate_source(empty, schema=False), empty.resolve())
        with self.assertRaises(ValueError):
            validate_source(empty)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.ledger = self.home/'ledger.db'
        self.row = dict(zip(core.FIELDS, ('m', 's', 1000, 'p', 'model', 5, 2, 0, 0, 0, 0)))

    def test_unchanged_export_keeps_file_and_local_only_does_not_relay(self):
        core.store([self.row], self.ledger, {'m': [{'id': 'remote', 'name': '远端'}]})
        path = self.home/'full.json'
        core.export(self.ledger, 'local', path)
        original = path.read_bytes()
        core.export(self.ledger, 'local', path)
        self.assertEqual(path.read_bytes(), original)
        core.export(self.ledger, 'local', self.home/'local.json', local_only=True)
        self.assertEqual(json.loads((self.home/'local.json').read_text(encoding='utf-8'))['records'], [])
        self.assertEqual(len(json.loads(path.read_text(encoding='utf-8'))['records']), 1)

    def test_receive_ignores_timestamp_and_tracks_stale_devices(self):
        from opencode_usage.sync import receive, status
        core.store([self.row], self.ledger)
        path = self.home/'snapshot.json'
        core.export(self.ledger, 'remote', path)
        data = json.loads(path.read_text(encoding='utf-8'))
        data['exported_at'] = '2000-01-01T00:00:00+00:00'
        receive(self.home, data, path)
        data['exported_at'] = '2001-01-01T00:00:00+00:00'
        self.assertTrue(receive(self.home, data, path, check_only=True))
        self.assertTrue(status(self.home)['devices']['remote']['stale'])

    def test_missing_local_db_still_imports_and_exports_without_browser(self):
        source = self.home/'remote.db'
        core.store([self.row], source, {'m': [{'id': 'remote', 'name': 'remote'}]})
        exchange_temp = tempfile.TemporaryDirectory()
        self.addCleanup(exchange_temp.cleanup)
        exchange = Path(exchange_temp.name)
        core.export(source, 'remote', exchange/'remote.snapshot.json')
        config = {'db': str(self.home/'missing.db'), 'exchange': str(exchange), 'device_name': 'local'}
        with patch.object(core, 'DEFAULT_LEDGER', self.ledger), patch('sys.stdout', io.StringIO()), patch('opencode_usage.actions.open_path') as browser:
            result = menu.refresh(config, 'local', self.home, interactive=False, open_report=False)
        self.assertFalse(result['ok'])
        self.assertEqual(result['records'], 1)
        browser.assert_not_called()
        self.assertTrue((self.home/'reports/report.html').is_file())
        self.assertEqual(json.loads((exchange/'local.snapshot.json').read_text(encoding='utf-8'))['records'], [])

    def test_report_settings_apply_offset_and_effective_price(self):
        from opencode_usage.dashboard import render
        core.store([self.row], self.ledger)
        core.atomic_json(self.home/'report-settings.json', {
            'timezone_offset': 0, 'usd_to_cny': 7,
            'prices': [{'provider': 'p', 'model': 'model', 'effective_from': '1970-01-01', 'input': 2, 'output': 4}]})
        payload = render(self.ledger, self.home/'report.html')
        self.assertEqual(payload['rows'][0]['t'], '1970-01-01 00:00')
        self.assertAlmostEqual(payload['rows'][0]['cost'], 18/1e6)
        self.assertFalse(payload['rows'][0]['cost_missing'])
        self.assertEqual(payload['timezone'], 'UTC+0')

    def test_json_sync_no_prompt_and_partial_failure_exit(self):
        from argparse import Namespace
        from opencode_usage.automation import run
        core.atomic_json(self.home/'menu-config.json', {'device_name': 'local', 'db': str(self.home/'missing.db')})
        stream = io.StringIO()
        with patch.object(core, 'DEFAULT_LEDGER', self.ledger), patch('opencode_usage.automation.identity', return_value='local'), patch('builtins.input', side_effect=AssertionError('must not prompt')), patch('sys.stdout', stream):
            with self.assertRaises(SystemExit) as error:
                run(Namespace(command='sync', json=True, no_open=True))
        self.assertEqual(error.exception.code, 1)
        self.assertFalse(json.loads(stream.getvalue())['ok'])


if __name__ == '__main__':
    unittest.main()
