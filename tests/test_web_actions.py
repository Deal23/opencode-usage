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
        self.assertIs(settings['compress_exports'], False)
        self.assertIs(settings['compress_backups'], False)
        self.assertFalse(self.config_path.exists())

        self.call('sync-save', **self.sync, compress_snapshots=True)
        self.assertIs(self.call('settings-get')['compress_exports'], False)
        self.call('export-dir-save', path=str(self.home), compress_exports=True)
        self.call('export-dir-save', path='')
        self.call('sync-save', **self.sync)
        saved = json.loads(self.config_path.read_text(encoding='utf-8'))
        self.assertNotIn('export_dir', saved)
        self.assertIs(saved['compress_exports'], True)
        self.assertIs(saved['compress_snapshots'], True)

        self.call('sync-save', **self.sync, compress_snapshots=False)
        settings = self.call('settings-get')
        self.assertIs(settings['compress_exports'], True)
        self.assertIs(settings['compress_snapshots'], False)
        self.call('export-dir-save', path='', compress_exports=False)
        self.assertIs(self.call('settings-get')['compress_exports'], False)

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

    def test_invalid_flags_do_not_partially_save_settings(self):
        self.call('export-dir-save', path=str(self.home), compress_exports=True)
        before = self.config.copy()
        on_disk = self.config_path.read_bytes()
        for invalid in (0, 1, 'false', None):
            for action, data in [('export-dir-save', dict(path='', compress_exports=invalid)),
                                 ('sync-save', dict(self.sync, compress_snapshots=invalid)),
                                 ('backup-settings-save', dict(compress_backups=invalid))]:
                with self.subTest(action=action, value=invalid), self.assertRaises(ValueError):
                    self.call(action, **data)
                self.assertEqual(self.config, before)
                self.assertEqual(self.config_path.read_bytes(), on_disk)
