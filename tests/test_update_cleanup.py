from http.client import HTTPException
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from opencode_usage import update
from opencode_usage.update import cleanup_stage, clean_workspace


class UpdateCleanupTests(unittest.TestCase):
    def test_only_recognized_files_in_installer_stage_are_removed(self):
        with tempfile.TemporaryDirectory() as tmp, patch('tempfile.gettempdir', return_value=tmp):
            stage = Path(tmp) / 'ocu-install-test'
            stage.mkdir()
            for name in ('install.py', 'result.txt', 'update.log', 'opencode_usage-1.whl', 'user.txt'):
                (stage / name).write_text('data')
            cleanup_stage(stage)
            self.assertEqual([p.name for p in stage.iterdir()], ['user.txt'])

    def test_unrecognized_location_is_untouched(self):
        with tempfile.TemporaryDirectory() as tmp, patch('tempfile.gettempdir', return_value=tmp):
            stage = Path(tmp) / 'workspace'
            stage.mkdir()
            (stage / 'result.txt').write_text('data')
            cleanup_stage(stage)
            self.assertTrue((stage / 'result.txt').exists())

    def test_workspace_overwrite_preserves_data_and_removes_other_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            for name in ('ledger.db', 'workspace-owner.json', 'report-settings.json', 'model-prices.json', '.ocusage.lock', 'unknown.txt'):
                (home / name).write_text('data')
            for name in ('prices', 'backups', 'reports', 'manual-exports', '.state'):
                (home / name).mkdir()
            (home / 'menu-config.json').write_text(json.dumps({'db': '', 'active_price_file': None}))
            (home / '.state/deepseek-price-migration.json').write_text('{}')
            (home / '.state/sync.log').write_text('log')
            clean_workspace(home, 'overwrite')
            for name in ('ledger.db', 'workspace-owner.json', 'report-settings.json', 'model-prices.json', '.ocusage.lock', 'prices', 'backups', '.state/deepseek-price-migration.json'):
                self.assertTrue((home / name).exists(), name)
            for name in ('unknown.txt', 'reports', 'manual-exports', '.state/sync.log'):
                self.assertFalse((home / name).exists(), name)

    def test_archive_preserves_nested_price_and_moves_other_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / 'custom').mkdir()
            (home / 'custom/price.json').write_text('[]')
            (home / 'menu-config.json').write_text(json.dumps({'active_price_file': str(home / 'custom/price.json')}))
            (home / 'unknown.txt').write_text('user content')
            (home / '.state').mkdir()
            (home / '.state/sync.log').write_text('log')
            archive = clean_workspace(home, 'archive')
            self.assertEqual((archive / 'unknown.txt').read_text(), 'user content')
            self.assertEqual((archive / '.state/sync.log').read_text(), 'log')
            self.assertTrue((home / 'custom/price.json').exists())

    def test_cleanup_keeps_configured_paths_and_their_containing_entries(self):
        for mode in ('overwrite', 'archive'):
            for db, price, sibling in (
                    ('source.db', '.state/custom/rates.json', '.state/custom/notes'),
                    ('.state/source.db', 'custom/rates.json', 'custom/notes'),
                    ('raw/nested/source.db', '.state/rates.json', 'raw/notes'),
                    ('../external/source.db', '../external/rates.json', '../external/notes')):
                with self.subTest(mode=mode, db=db), tempfile.TemporaryDirectory() as tmp:
                    home = Path(tmp) / 'workspace'
                    (home / '.state').mkdir(parents=True)
                    sync_price = '.state/sync/rules.json'
                    kept = [db + suffix for suffix in ('', '-wal', '-shm', '-journal')] + [price, sync_price, sibling]
                    for name in kept:
                        path = home / name
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_bytes(name.encode())
                    (home / 'menu-config.json').write_text(json.dumps({
                        'db': str(home / db), 'active_price_file': str(home / price),
                        'price_sync_file': str(home / sync_price)}))
                    decoy = 'source.db' if db.startswith('.state/') else '.state/source.db'
                    (home / decoy).write_bytes(b'unrelated')
                    archive = clean_workspace(home, mode)
                    for name in kept:
                        self.assertEqual((home / name).read_bytes(), name.encode())
                    self.assertFalse((home / decoy).exists())
                    if mode == 'archive':
                        self.assertEqual((archive / decoy).read_bytes(), b'unrelated')

    def test_cleanup_uses_filesystem_case_rules(self):
        for mode in ('overwrite', 'archive'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp) / 'Workspace'
                names = ('Ledger.DB', 'Ledger.DB-WaL', 'BackUps/old.db', '.STATE/InBox/pending',
                         'Source.DB', 'Source.DB-WaL', '.STATE/Rates/Active.json')
                for name in names:
                    path = home / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(b'keep')
                insensitive = (home / 'ledger.db').is_file()
                if insensitive:
                    alias = Path(tmp) / 'workspace'
                    (home / 'Menu-Config.JSON').write_text(json.dumps({
                        'db': str(alias / 'source.db'), 'active_price_file': str(alias / '.state/rates/active.json')}))
                (home / '.STATE/junk').touch()
                clean_workspace(home, mode)
                for name in names:
                    self.assertEqual((home / name).is_file(), insensitive, name)
                self.assertFalse((home / '.STATE/junk').exists())

    def test_uncertain_configured_paths_stop_cleanup_before_any_changes(self):
        for mode in ('overwrite', 'archive'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp)
                (home / 'unknown').write_bytes(b'untouched')
                cases = [('db', str(home / 'missing')), ('active_price_file', str(home / 'missing')), ('db', [])]
                try:
                    (home / 'alias').symlink_to(home, target_is_directory=True)
                except OSError:
                    pass  # Not all Windows accounts can create a symlink.
                else:
                    cases.append(('db', str(home / 'alias/unknown')))
                for key, value in cases:
                    (home / 'menu-config.json').write_text(json.dumps({key: value}))
                    with self.assertRaises((OSError, ValueError)):
                        clean_workspace(home, mode)
                    self.assertEqual((home / 'unknown').read_bytes(), b'untouched')
                    self.assertFalse((home / 'backups').exists())

    def test_cleanup_preserves_pending_inbox_in_both_modes(self):
        for mode in ('overwrite', 'archive'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp)
                pending = home / '.state/inbox/nested/pending.snapshot.json'
                pending.parent.mkdir(parents=True)
                pending.write_bytes(b'pending import')
                (home / 'reports').mkdir()
                clean_workspace(home, mode)
                self.assertEqual(pending.read_bytes(), b'pending import')
                self.assertFalse((home / 'reports').exists())

    def test_cleanup_preserves_root_price_markers_in_both_modes(self):
        for mode in ('overwrite', 'archive'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp)
                for name in ('deepseek-price-migration.json', 'opencode-price-migration.json',
                             'reverix-price-migration.json'):
                    (home / name).write_text('{}', encoding='utf-8')
                (home / 'reports').mkdir()
                clean_workspace(home, mode)
                for name in ('deepseek-price-migration.json', 'opencode-price-migration.json',
                             'reverix-price-migration.json'):
                    self.assertTrue((home / name).is_file(), name)
                self.assertFalse((home / 'reports').exists())

    def test_malformed_pending_update_is_reported_and_preserved(self):
        for value in ([], {'stage': ''}, {'stage': 3}, {'stage': '/tmp/stage', 'mode': 'delete'}):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp)
                pointer = home / 'pending-update.json'
                pointer.write_text(json.dumps(value), encoding='utf-8')
                with patch('sys.stdout', io.StringIO()) as output:
                    update.previous_result(home)
                self.assertIn('无法确认', output.getvalue())
                self.assertTrue(pointer.exists())

    def test_malformed_pending_result_is_not_treated_as_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            stage = home / 'stage'
            stage.mkdir()
            (stage / 'result.txt').write_text('success', encoding='utf-8')
            pointer = home / 'pending-update.json'
            pointer.write_text(json.dumps({'stage': str(stage), 'mode': 'overwrite'}), encoding='utf-8')
            with patch('sys.stdout', io.StringIO()) as output:
                update.previous_result(home)
            self.assertIn('无法确认', output.getvalue())
            self.assertTrue(pointer.exists())

    def test_http_exceptions_are_nonfatal_for_version_checks(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch('opencode_usage.core.DEFAULT_LEDGER', Path(tmp) / 'ledger.db'), \
             patch.object(update, 'urlopen', side_effect=HTTPException('bad response')):
            self.assertIn('暂无法检查更新', update.check(force=True))

    def test_version_tuple_rejects_non_strings(self):
        for value in (None, 1, [], '1.2', '1.2.3-beta'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                update.version_tuple(value)
