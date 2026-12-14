import tempfile
import json
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from opencode_usage.reporting import initialize_prices
from opencode_usage.workspace import organize_prices, price_path
from opencode_usage.prices import sync_file
from opencode_usage import core, menu, prices, reporting, workspace


class PriceFileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        patcher = patch('pathlib.Path.home', return_value=self.home)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_initialize_preserves_user_file(self):
        path = initialize_prices(self.home)
        self.assertEqual(path, self.home/'prices/model-prices.json')
        path.write_text('[]', encoding='utf-8')
        self.assertEqual(initialize_prices(self.home).read_text(encoding='utf-8'), '[]')
        self.assertEqual(sorted(p.name for p in path.parent.iterdir()), ['model-prices.json'])

    def test_legacy_price_files_migrate_without_losing_data(self):
        for name in ('model-prices.json', 'reverix-prices.json'):
            (self.home/name).write_text(name, encoding='utf-8')
            self.assertEqual(price_path(self.home, name), self.home/name)
        organize_prices(self.home)
        for name in ('model-prices.json', 'reverix-prices.json'):
            self.assertFalse((self.home/name).exists())
            self.assertEqual(price_path(self.home, name).read_text(encoding='utf-8'), name)

    def test_price_migration_conflict_preserves_both_files(self):
        (self.home/'model-prices.json').write_text('old', encoding='utf-8')
        (self.home/'reverix-prices.json').write_text('legacy', encoding='utf-8')
        (self.home/'prices').mkdir()
        (self.home/'prices/reverix-prices.json').write_text('new', encoding='utf-8')
        with self.assertRaises(ValueError):
            organize_prices(self.home)
        self.assertEqual((self.home/'model-prices.json').read_text(encoding='utf-8'), 'old')
        self.assertEqual((self.home/'reverix-prices.json').read_text(encoding='utf-8'), 'legacy')
        self.assertEqual((self.home/'prices/reverix-prices.json').read_text(encoding='utf-8'), 'new')

    def test_identical_legacy_file_is_archived_and_repeatable(self):
        (self.home/'prices').mkdir()
        (self.home/'model-prices.json').write_text('[]')
        (self.home/'prices/model-prices.json').write_text('[]')
        organize_prices(self.home)
        self.assertFalse((self.home/'model-prices.json').exists())
        backup, = (self.home/'backups/legacy-files').glob('model-prices.json.*.bak')
        self.assertEqual(backup.read_text(encoding='utf-8'), '[]')
        organize_prices(self.home)
        self.assertEqual((self.home/'prices/model-prices.json').read_text(encoding='utf-8'), '[]')

    def test_report_rules_migrated_with_backup_and_precedence(self):
        rule = dict(provider='p', model='m', effective_from='2026-01-01', input=1)
        other = dict(rule, input=2)
        (self.home/'report-settings.json').write_text(json.dumps({'prices': [rule], 'usd_to_cny': 7}))
        (self.home/'prices').mkdir()
        (self.home/'prices/model-prices.json').write_text(json.dumps([other]))
        result = initialize_prices(self.home)
        self.assertEqual(json.loads(result.read_text(encoding='utf-8'))[0], rule)
        migrated = json.loads(result.read_text(encoding='utf-8'))
        self.assertEqual(json.loads((self.home/'report-settings.json').read_text(encoding='utf-8'))['prices'], [])
        backup, = (self.home/'backups').glob('report-settings-before-price-migration-*.json')
        self.assertEqual(json.loads(backup.read_text(encoding='utf-8'))['prices'], [rule])
        previous, = (self.home/'backups').glob('model-prices-before-migration-*.json')
        self.assertEqual(json.loads(previous.read_text(encoding='utf-8')), [other])
        initialize_prices(self.home)
        self.assertEqual(json.loads(result.read_text(encoding='utf-8')), migrated)

    def test_sync_file_merge_conflict_and_missing(self):
        local = initialize_prices(self.home)
        shared = self.home/'shared.json'
        first = dict(provider='p', model='a', effective_from='2026-01-01', input=1)
        second = dict(provider='p', model='b', effective_from='2026-01-01', input=2)
        local.write_text(json.dumps([first]))
        shared.write_text(json.dumps([second]))
        self.assertEqual(sync_file(self.home, shared), 2)
        self.assertEqual(json.loads(local.read_text(encoding='utf-8')), [first, second])
        self.assertEqual(json.loads(shared.read_text(encoding='utf-8')), [first, second])
        shared.write_text(json.dumps([dict(first, input=3)]))
        before = local.read_bytes(), shared.read_bytes()
        with self.assertRaises(ValueError):
            sync_file(self.home, shared)
        self.assertEqual((local.read_bytes(), shared.read_bytes()), before)
        self.assertEqual(sync_file(self.home, shared, 'overwrite'), 2)
        self.assertEqual(json.loads(local.read_text(encoding='utf-8')), [dict(first, input=3), second])
        backup, = (self.home/'backups').glob('model-prices-before-sync-*.json')
        self.assertEqual(json.loads(backup.read_text(encoding='utf-8')), [first, second])
        shared.write_text(json.dumps([second]))
        self.assertEqual(sync_file(self.home, shared, 'replace'), 1)
        self.assertEqual(json.loads(local.read_text(encoding='utf-8')), [second])
        self.assertEqual(json.loads(shared.read_text(encoding='utf-8')), [second])
        backups = list((self.home/'backups').glob('model-prices-before-sync-*.json'))
        self.assertEqual(len(backups), 2)
        self.assertTrue(any(json.loads(p.read_text(encoding='utf-8')) == [dict(first, input=3), second] for p in backups))
        with self.assertRaises(ValueError):
            sync_file(self.home, self.home/'missing.json')

    def test_active_file_writes_and_missing_file_errors(self):
        initialize_prices(self.home)
        shared = self.home/'shared.json'
        shared.write_text('[]')
        core.atomic_json(self.home/'menu-config.json', {'active_price_file': str(shared)})
        rule = dict(provider='p', model='m', effective_from='2026-01-01', input=2)
        prices.save_rule(self.home, rule)
        self.assertEqual(json.loads(shared.read_text(encoding='utf-8')), [rule])
        self.assertIn(rule, reporting.report_settings(self.home)['prices'])
        shared.unlink()
        with self.assertRaisesRegex(ValueError, '不可用'):
            reporting.report_settings(self.home)

    def test_workspace_migration_rebases_active_price_but_not_external_sync_or_db(self):
        source = self.home/'workspace'
        rates = Path('custom prices')/'rates.json'
        core.atomic_bytes(source/rates, b'[ ]\n')
        alias = self.home/'WORKSPACE'
        if not alias.exists():  # Exercise an alternate spelling on either kind of filesystem.
            try:
                alias.symlink_to(source, target_is_directory=True)
            except OSError:  # Some Windows accounts cannot create a symlink.
                alias = source
        shared = self.home/'workspace-shared'/'rates.json'
        core.atomic_bytes(shared, b'[]\n')
        config = {'active_price_file': str(alias/rates),
                  'price_sync_file': str(shared.parent/'..'/'workspace-shared'/shared.name),
                  'db': str(source/'..'/'source.db'), 'note': str(alias/rates)}
        original = json.dumps(config, indent=2).encode('utf-8')
        core.atomic_bytes(source/'menu-config.json', original)
        core.store([], source/'ledger.db')
        ledger = (source/'ledger.db').read_bytes()

        moved = workspace.migrate(source, self.home/'moved')
        self.assertEqual(json.loads((moved/'menu-config.json').read_text(encoding='utf-8')),
                         dict(config, active_price_file=str(moved/rates)))
        offline = source.rename(self.home/'offline')
        rule = dict(provider='p', model='m', effective_from='2026-01-01', input=2)
        prices.save_rule(workspace.current(), rule)
        self.assertEqual(json.loads((moved/rates).read_text(encoding='utf-8')), [rule])
        self.assertEqual((offline/rates).read_bytes(), b'[ ]\n')
        self.assertEqual((offline/'menu-config.json').read_bytes(), original)
        self.assertEqual((offline/'ledger.db').read_bytes(), ledger)
        self.assertEqual(shared.read_bytes(), b'[]\n')

    def test_workspace_migration_rebases_translated_sync_path(self):
        source = self.home/'workspace'
        rates = Path('custom')/'sync.json'
        core.atomic_bytes(source/rates, b'[]\n')
        rule = dict(provider='p', model='m', effective_from='2026-01-01', input=1)
        core.atomic_json(price_path(source, 'model-prices.json'), [rule])
        windows = r'Q:\workspace\custom\sync.json'
        core.atomic_json(source/'menu-config.json', {'price_sync_file': windows})
        wsl = SimpleNamespace(name='posix', path=os.path, environ=os.environ,
                              uname=lambda: SimpleNamespace(release='microsoft-standard-WSL2'))
        with patch('opencode_usage.paths.os', wsl), patch('opencode_usage.paths.subprocess.run',
                   return_value=SimpleNamespace(stdout=str(source/rates) + '\n')):
            moved = workspace.migrate(source, self.home/'moved')
        offline = source.rename(self.home/'offline')
        config = json.loads((moved/'menu-config.json').read_text(encoding='utf-8'))
        self.assertEqual(config, {'price_sync_file': str(moved/rates)})
        sync_file(workspace.current(), config['price_sync_file'])
        self.assertEqual(json.loads((moved/rates).read_text(encoding='utf-8')), [rule])
        self.assertEqual((offline/rates).read_bytes(), b'[]\n')

    def test_workspace_migration_preserves_config_bytes_when_nothing_is_rebased(self):
        source = self.home/'workspace'
        source.mkdir()
        shared = self.home/'workspace-shared'/'prices.json'
        core.atomic_bytes(shared, b'[]\n')
        external = f'  "{shared}"  '
        for i, data in enumerate((None, {}, {'active_price_file': None, 'price_sync_file': ''},
                                  {'active_price_file': external, 'price_sync_file': external})):
            with self.subTest(config=data):
                if data is not None:
                    (source/'menu-config.json').write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
                moved = workspace.migrate(source, self.home/f'moved-{i}')
                if data is None:
                    self.assertFalse((moved/'menu-config.json').exists())
                else:
                    self.assertEqual((moved/'menu-config.json').read_bytes(), (source/'menu-config.json').read_bytes())
                if data and data.get('active_price_file'):
                    self.assertTrue(workspace.active_price_path(moved).samefile(shared))
                else:
                    default = workspace.active_price_path(moved)
                    self.assertEqual(default, moved/'prices'/'model-prices.json')
                    self.assertFalse(default.exists())

    def test_workspace_migration_does_not_replace_a_missing_explicit_price_with_the_default(self):
        source = self.home/'workspace'
        rates = Path('missing')/'rates.json'
        core.atomic_json(source/'menu-config.json', {'active_price_file': str(source/rates)})
        core.atomic_json(price_path(source, 'model-prices.json'), [])
        moved = workspace.migrate(source, self.home/'moved')
        self.assertEqual(json.loads((moved/'menu-config.json').read_text(encoding='utf-8')),
                         {'active_price_file': str(moved/rates)})
        self.assertFalse((moved/rates).exists())
        with self.assertRaisesRegex(ValueError, '不可用'):
            workspace.active_price_path(moved)

    def test_workspace_migration_rejects_malformed_price_setting_before_switch(self):
        source, moved = self.home/'workspace', self.home/'moved'
        config = {'active_price_file': str(source/'rates.json'), 'price_sync_file': ['invalid']}
        core.atomic_json(source/'menu-config.json', config)
        core.atomic_json(workspace.pointer(), {'workspace': str(source)})
        with self.assertRaisesRegex(ValueError, 'price_sync_file'):
            workspace.migrate(source, moved)
        self.assertEqual(workspace.current(), source)
        self.assertFalse(moved.exists())
        self.assertEqual(list(self.home.glob('.ocu-migrate-*')), [])
        self.assertEqual(json.loads((source/'menu-config.json').read_text(encoding='utf-8')), config)

    def test_sync_detects_file_changed_during_merge(self):
        local = initialize_prices(self.home)
        local.write_text('[]')
        shared = self.home/'shared.json'
        shared.write_text('[]')
        original = Path.read_text
        count = 0
        def changed(path, *args, **kwargs):
            nonlocal count
            if path == shared:
                count += 1
                if count == 2:
                    path.write_text('[{"provider":"p","model":"m","effective_from":"2026-01-01","input":1}]')
            return original(path, *args, **kwargs)
        with patch.object(Path, 'read_text', changed):
            with self.assertRaisesRegex(ValueError, '发生变化'):
                sync_file(self.home, shared)
        self.assertEqual(local.read_text(encoding='utf-8'), '[]')
        self.assertIn('"provider"', shared.read_text(encoding='utf-8'))

    def test_terminal_switch_back_preserves_shared_updates(self):
        initialize_prices(self.home)
        shared = self.home/'shared.json'
        shared.write_text('[]')
        config = {'active_price_file': str(shared)}
        rule = dict(provider='p', model='m', effective_from='2026-01-01', input=2)
        core.atomic_json(self.home/'menu-config.json', config)
        prices.save_rule(self.home, rule)
        with patch.object(menu, 'prompt', side_effect=['6', '-', '0']), patch.object(menu, 'notice'):
            menu.sync_preferences(self.home, config)
        self.assertNotIn('active_price_file', config)
        self.assertIn(rule, reporting.report_settings(self.home)['prices'])

    def test_terminal_offline_local_restore_requires_confirmation(self):
        initialize_prices(self.home)
        config = {'active_price_file': str(self.home/'missing.json')}
        core.atomic_json(self.home/'menu-config.json', config)
        with patch.object(menu, 'prompt', side_effect=['6', '-', 'n', '0']), patch.object(menu, 'notice'):
            menu.sync_preferences(self.home, config)
        self.assertIn('active_price_file', config)
        with patch.object(menu, 'prompt', side_effect=['6', '-', 'LOCAL', '0']), patch.object(menu, 'notice'):
            menu.sync_preferences(self.home, config)
        self.assertNotIn('active_price_file', config)
        self.assertIsInstance(reporting.report_settings(self.home)['prices'], list)

if __name__ == '__main__':
    unittest.main()
