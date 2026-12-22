import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from types import SimpleNamespace
from unittest.mock import patch

from opencode_usage.web_actions import settings_from_browser


class BrowserCompressionSettingsTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.config = {}
        self.context = SimpleNamespace(home=self.home, device='local', config=self.config,
                                       operation_lock=Lock(), restart_required=Event())
        self.sync = {'exchange': '', 'sync_metadata': False, 'relay_history': False}
        self.config_path = self.home / 'menu-config.json'

    def call(self, action, **data):
        return settings_from_browser(self.context, action, data)

    def test_preferences_are_independent_and_legacy_payloads_preserve_them(self):
        settings = self.call('settings-get')
        self.assertIs(settings['compress_snapshots'], False)
        self.assertIs(settings['compress_exports'], True)
        self.assertIs(settings['compress_backups'], False)
        self.assertFalse(self.config_path.exists())

        self.call('sync-save', **self.sync, compress_snapshots=True)
        self.assertIs(self.call('settings-get')['compress_exports'], True)
        self.call('export-dir-save', path=str(self.home))  # Older dashboard omits the flag.
        self.assertIs(self.call('settings-get')['compress_exports'], True)
        self.call('export-dir-save', path='', compress_exports=False)
        self.call('sync-save', **self.sync)
        saved = json.loads(self.config_path.read_text(encoding='utf-8'))
        self.assertNotIn('export_dir', saved)
        self.assertIs(saved['compress_exports'], False)
        self.assertIs(saved['compress_snapshots'], True)

        self.call('export-dir-save', path='')  # Omitting the flag must not undo an opt-out.
        self.call('sync-save', **self.sync, compress_snapshots=False)
        settings = self.call('settings-get')
        self.assertIs(settings['compress_exports'], False)
        self.assertIs(settings['compress_snapshots'], False)
        self.call('export-dir-save', path='', compress_exports=True)
        self.assertIs(self.call('settings-get')['compress_exports'], True)

    def test_custom_export_retention_is_opt_in_and_scoped_to_chosen_directory(self):
        key = 'keep_latest_custom_export'
        self.assertIs(self.call('settings-get')[key], False)
        with self.assertRaises(ValueError):
            self.call('export-dir-save', path='', keep_latest_custom_export=True)
        self.call('export-dir-save', path=str(self.home), keep_latest_custom_export=True)
        self.call('export-dir-save', path=str(self.home), compress_exports=False)
        self.assertIs(self.call('settings-get')[key], True)  # Older dashboard, same path.
        self.assertIs(json.loads(self.config_path.read_text(encoding='utf-8'))[key], True)
        with TemporaryDirectory() as new:
            self.call('export-dir-save', path=new)
        self.assertIs(self.call('settings-get')[key], False)

    def test_maintenance_save_is_independent_of_general_sync_and_export_settings(self):
        self.call('export-dir-save', path='', compress_exports=True)
        self.call('sync-save', **self.sync, compress_snapshots=True)
        self.assertIs(self.call('settings-get')['compress_backups'], False)
        before = self.config.copy()
        self.call('backup-settings-save', compress_backups=True)
        self.assertEqual(self.config, dict(before, compress_backups=True))

        # Old dashboards do not send compress_backups in any of these requests.
        self.call('settings-save', timezone_offset=0, usd_to_cny=7, check_updates=False)
        self.call('export-dir-save', path='')
        self.call('sync-save', **self.sync)
        saved = json.loads(self.config_path.read_text(encoding='utf-8'))
        self.assertIs(saved['compress_backups'], True)
        self.assertIs(self.call('settings-get')['compress_backups'], True)
        self.call('backup-settings-save', compress_backups=False)
        self.assertEqual(json.loads(self.config_path.read_text(encoding='utf-8')), dict(saved, compress_backups=False))
        self.assertIs(self.call('settings-get')['compress_exports'], True)
        self.assertIs(self.call('settings-get')['compress_snapshots'], True)

    def test_list_and_restore_both_formats_regardless_of_new_backup_preference(self):
        from opencode_usage import core
        from opencode_usage.interaction import state
        ledger = self.home/'ledger.db'
        row = dict(zip(core.FIELDS, ('m', 's', 1000, 'p', 'model', 5, 2, 0, 0, 0, 0)))
        core.store([row], ledger)
        self.call('backup-create')
        plain, = self.call('backup-list')['backups']
        self.assertTrue(plain.endswith('.db'))

        core.store([dict(row, message_id='m2')], ledger)
        self.call('backup-settings-save', compress_backups=True)
        self.call('backup-create')
        names = set(self.call('backup-list')['backups'])
        self.assertIn(plain, names)
        zipped, = names - {plain}
        self.assertTrue(zipped.endswith('.db.gz'))
        with patch('opencode_usage.actions.show_report', return_value={}):
            with self.assertRaisesRegex(ValueError, 'RESTORE'):
                self.call('backup-restore', name=plain)
            self.assertEqual(set(state(ledger)), {'m', 'm2'})
            self.call('backup-restore', name=plain, confirm='RESTORE')
            self.assertEqual(set(state(ledger)), {'m'})
            self.call('backup-settings-save', compress_backups=False)
            self.assertIn(zipped, self.call('backup-list')['backups'])
            self.call('backup-restore', name=zipped, confirm='RESTORE')
            self.assertEqual(set(state(ledger)), {'m', 'm2'})

    def test_manual_import_prices_new_and_updated_usage_before_reporting(self):
        from contextlib import closing
        from opencode_usage import core, menu
        ledger, remote, snapshot = (self.home/name for name in ('ledger.db', 'remote.db', 'remote.json'))
        row = dict(zip(core.FIELDS, ('m', 's', 1000, 'p', 'm', 1_000_000, 0, 0, 0, 0, 0)))
        core.atomic_json(self.home/'model-prices.json', [dict(provider='p', model='m', effective_from='1970-01-01', input=3)])
        with patch.object(core, 'DEFAULT_LEDGER', ledger), patch('opencode_usage.interaction.configured_providers', return_value={}):
            core.store([row], remote)
            core.export(remote, 'remote', snapshot)
            preview = self.call('import-preview', path=str(snapshot))
            self.call('import-confirm', path=str(snapshot), digest=preview['digest'])
            with closing(core.readonly(ledger)) as db:
                self.assertEqual(db.execute('SELECT cost_cny FROM reference_costs').fetchone(), (3,))
            core.store([dict(row, input=2_000_000)], remote)
            core.export(remote, 'remote', snapshot)
            with patch.object(menu, 'prompt', return_value='y'), patch.object(menu, 'notice'):
                menu.merge_files([snapshot], self.home, self.config)
            with closing(core.readonly(ledger)) as db:
                self.assertEqual(db.execute('SELECT cost_cny FROM reference_costs').fetchone(), (6,))

    def test_invalid_exchange_does_not_replace_prices_or_settings(self):
        from opencode_usage import core
        self.call('sync-save', **self.sync)
        before, on_disk = self.config.copy(), self.config_path.read_bytes()
        local, shared = self.home/'model-prices.json', self.home/'shared.json'
        core.atomic_json(local, [dict(provider='p', model='m', effective_from='2020-01-01', input=1)])
        core.atomic_json(shared, [])
        original = local.read_bytes()
        with self.assertRaisesRegex(ValueError, '交换目录'):
            self.call('sync-save', **dict(self.sync, exchange=str(self.home)), price_sync_file=str(shared),
                      price_sync_mode='replace', confirm_price_overwrite=True)
        self.assertEqual((local.read_bytes(), self.config, self.config_path.read_bytes()), (original, before, on_disk))
        self.assertFalse((self.home/'backups').exists())

    def test_shared_default_export_is_rejected_in_either_settings_order(self):
        with TemporaryDirectory() as folder:
            shared = Path(folder)
            nested = shared/'exports'
            nested.mkdir()
            self.call('export-dir-save', path=str(nested))
            with self.assertRaisesRegex(ValueError, '默认导出目录'):
                self.call('sync-save', **dict(self.sync, exchange=str(shared)))
            self.assertNotIn('exchange', self.config)
            self.call('export-dir-save', path='')
            self.call('sync-save', **dict(self.sync, exchange=str(shared)))
            with self.assertRaisesRegex(ValueError, '默认导出目录'):
                self.call('export-dir-save', path=str(shared))
            self.assertNotIn('export_dir', self.config)

    def test_invalid_flags_do_not_partially_save_settings(self):
        self.call('export-dir-save', path=str(self.home), compress_exports=True)
        before = self.config.copy()
        on_disk = self.config_path.read_bytes()
        for invalid in (0, 1, 'false', None):
            for action, data in [('export-dir-save', dict(path='', compress_exports=invalid)),
                                 ('export-dir-save', dict(path=str(self.home), keep_latest_custom_export=invalid)),
                                 ('sync-save', dict(self.sync, compress_snapshots=invalid)),
                                 ('backup-settings-save', dict(compress_backups=invalid))]:
                with self.subTest(action=action, value=invalid), self.assertRaises(ValueError):
                    self.call(action, **data)
                self.assertEqual(self.config, before)
                self.assertEqual(self.config_path.read_bytes(), on_disk)
