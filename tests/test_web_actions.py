import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from types import SimpleNamespace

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

    def test_invalid_flags_do_not_partially_save_settings(self):
        self.call('export-dir-save', path=str(self.home), compress_exports=True)
        before = self.config.copy()
        on_disk = self.config_path.read_bytes()
        for invalid in (0, 1, 'false', None):
            for action, data in [('export-dir-save', dict(path='', compress_exports=invalid)),
                                 ('sync-save', dict(self.sync, compress_snapshots=invalid))]:
                with self.subTest(action=action, value=invalid), self.assertRaises(ValueError):
                    self.call(action, **data)
                self.assertEqual(self.config, before)
                self.assertEqual(self.config_path.read_bytes(), on_disk)
