from contextlib import contextmanager, ExitStack
from http.client import HTTPException
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from opencode_usage import core, update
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

    def test_redirected_stage_is_untouched(self):
        with tempfile.TemporaryDirectory() as tmp, patch('tempfile.tempdir', tmp):
            stage = Path(tmp) / 'ocu-install-test'
            stage.mkdir()
            log = stage / 'update.log'
            log.write_bytes(b'keep')
            with patch('opencode_usage.safety._redirects_path', return_value=True):
                cleanup_stage(stage)
            self.assertEqual(log.read_bytes(), b'keep')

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

    def test_successful_legacy_pending_consumes_stage_but_preserves_workspace(self):
        for mode in ('overwrite', 'archive'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp, patch('tempfile.tempdir', tmp):
                home = Path(tmp) / 'workspace'
                (home / 'reports').mkdir(parents=True)
                report = home / 'reports/user.txt'
                report.write_bytes(b'user report')
                stage = Path(tmp) / 'ocu-install-old'
                stage.mkdir()
                (stage / 'result.txt').write_bytes(b'0')
                pointer = home / 'pending-update.json'
                pointer.write_text(json.dumps({'stage': str(stage), 'mode': mode}), encoding='utf-8')
                with patch('sys.stdout', io.StringIO()) as output:
                    update.previous_result(home)
                self.assertIn('成功', output.getvalue())
                self.assertIn('工作目录已保留', output.getvalue())
                self.assertEqual(report.read_bytes(), b'user report')
                self.assertFalse((home / 'backups').exists())
                self.assertFalse(pointer.exists())
                self.assertFalse(stage.exists())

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
             patch.dict(vars(core), DEFAULT_LEDGER=Path(tmp) / 'ledger.db'), \
             patch.object(update, 'urlopen', side_effect=HTTPException('bad response')):
            self.assertIn('暂无法检查更新', update.check(force=True))

    def test_version_tuple_rejects_non_strings(self):
        for value in (None, 1, [], '1.2', '1.2.3-beta'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                update.version_tuple(value)


class WindowsWorkerTests(unittest.TestCase):
    wheel = 'opencode_usage-test.whl'

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.home = self.root / 'workspace'
        self.home.mkdir()
        self.pointer = self.home / '.state/pending-update.json'
        stack.enter_context(patch('tempfile.tempdir', str(self.root)))
        stack.enter_context(patch.dict(os.environ, HOME=str(self.root), USERPROFILE=str(self.root)))
        stack.enter_context(patch.dict(vars(core), DEFAULT_LEDGER=self.root / 'default/ledger.db'))
        # Select only the updater's Windows branch, not pathlib's path flavour.
        stack.enter_context(patch.object(update, 'os', wraps=os)).name = 'nt'
        for flag in ('CREATE_NEW_PROCESS_GROUP', 'DETACHED_PROCESS'):
            stack.enter_context(patch.object(update.subprocess, flag, 0, create=True))
        self.popen = stack.enter_context(patch.object(update.subprocess, 'Popen'))
        stack.enter_context(patch.object(update.subprocess, 'run')).return_value.returncode = 0
        self.output = stack.enter_context(patch('sys.stdout', io.StringIO()))

        def built_package(tmp):
            (tmp / 'wheels').mkdir()
            (tmp / 'wheels' / self.wheel).write_bytes(b'wheel')
            return tmp

        self.download = stack.enter_context(patch.object(update, 'download_source', side_effect=built_package))

    def test_preparation_errors_remove_partial_files(self):
        def fail_copy(source, dest):
            dest.write_bytes(b'partial')
            raise OSError('copy failed')

        def fail_script(path, *args, **kwargs):
            path.write_bytes(b'partial')
            raise OSError('script failed')

        for message, fault in (
                ('copy failed', patch.object(update.shutil, 'copy2', fail_copy)),
                ('script failed', patch.object(Path, 'write_text', fail_script)),
                ('marker failed', patch.object(update.os, 'fsync', side_effect=OSError('marker failed')))):
            with self.subTest(message=message), fault:
                self.assertFalse(update.install(self.home))
                self.assertIn(message, self.output.getvalue())
                self.popen.assert_not_called()
                self.assertFalse(list(self.root.glob('ocu-install-*')))
                self.assertFalse(list(self.home.rglob('*pending-update*')))

    def test_popen_error_removes_only_our_files_and_marker(self):
        other = self.root / 'ocu-install-previous'
        other.mkdir()
        (other / 'update.log').write_bytes(b'other log')
        other_record = json.dumps({'stage': str(other), 'mode': None}).encode()
        for replaced in (False, True):
            def fail(cmd, **kwargs):
                stage = Path(cmd[1]).parent
                self.assertEqual(json.loads(self.pointer.read_bytes())['stage'], str(stage))
                if replaced:
                    self.pointer.write_bytes(other_record)
                    (stage / 'unknown').write_bytes(b'keep')
                raise OSError('Popen failed')

            with self.subTest(replaced=replaced):
                self.popen.side_effect = fail
                self.assertFalse(update.install(self.home))
                self.assertIn('Popen failed', self.output.getvalue())
                stage = Path(self.popen.call_args.args[0][1]).parent
                if replaced:
                    self.assertEqual(self.pointer.read_bytes(), other_record)
                    self.assertEqual(list(stage.iterdir()), [stage / 'unknown'])
                    self.assertEqual((stage / 'unknown').read_bytes(), b'keep')
                else:
                    self.assertFalse(self.pointer.exists())
                    self.assertFalse(stage.exists())
                self.assertEqual((other / 'update.log').read_bytes(), b'other log')

    def test_existing_and_concurrently_published_pending_records_are_not_replaced(self):
        other = self.root / 'ocu-install-pending'
        other.mkdir()
        record = json.dumps({'stage': str(other)}).encode()
        with patch.object(update.os, 'fsync', side_effect=lambda fd: self.pointer.write_bytes(record)):
            self.assertFalse(update.install(self.home))  # A pointer appeared during preparation.
        self.download.reset_mock()
        self.assertFalse(update.install(self.home))  # Already pending at entry: no download either.
        self.download.assert_not_called()
        self.popen.assert_not_called()
        self.assertEqual(self.pointer.read_bytes(), record)
        self.assertEqual(list(self.root.glob('ocu-install-*')), [other])
        self.assertEqual(list(self.pointer.parent.iterdir()), [self.pointer])

    def test_log_close_error_after_popen_does_not_undo_handoff(self):
        original_open = Path.open

        @contextmanager
        def close_error(path, *args, **kwargs):
            with original_open(path, *args, **kwargs) as stream:
                yield stream
            if path.name == 'update.log':
                raise OSError('parent log close failed')

        with patch.object(Path, 'open', close_error):
            update.install(self.home)
        self.popen.assert_called_once()
        self.assertIn('parent log close failed', self.output.getvalue())
        stage = Path(json.loads(self.pointer.read_bytes())['stage'])
        self.assertEqual({p.name for p in stage.iterdir()}, {self.wheel, 'install.py', 'update.log'})

    def test_result_consumer_does_not_unlink_a_replacement(self):
        self.assertTrue(update.install(self.home))
        stage = Path(json.loads(self.pointer.read_bytes())['stage'])
        (stage / 'result.txt').write_bytes(b'0')
        other = self.root / 'ocu-install-previous'
        other.mkdir()
        replacement = json.dumps({'stage': str(other), 'mode': None}).encode()

        def switch_on_success(message, kind):
            if kind == 'ok':
                self.pointer.write_bytes(replacement)

        with patch.object(update, 'notice', side_effect=switch_on_success):
            update.previous_result(self.home)
        self.assertEqual(self.pointer.read_bytes(), replacement)

    def test_launched_worker_keeps_stage_until_result_and_preserves_failure_diagnostics(self):
        for code in ('0', '7'):
            with self.subTest(code=code):
                self.assertTrue(update.install(self.home))
                record = self.pointer.read_bytes()
                stage = Path(json.loads(record)['stage'])
                update.previous_result(self.home)  # No result yet; worker may still need everything.
                self.assertEqual(self.pointer.read_bytes(), record)
                self.assertEqual({p.name for p in stage.iterdir()}, {self.wheel, 'install.py', 'update.log'})
                log = stage / 'update.log'
                log.write_bytes(b'worker output')
                (stage / 'result.txt').write_text(code, encoding='utf-8')
                update.previous_result(self.home)
                self.assertFalse(self.pointer.exists())
                if code == '0':
                    self.assertFalse(stage.exists())
                else:
                    self.assertIn(f'上次更新失败（{code}），可重新安装；日志：{log}', self.output.getvalue())
                    self.assertEqual(log.read_bytes(), b'worker output')
                    self.assertEqual({p.name for p in stage.iterdir()}, {self.wheel, 'install.py', 'update.log', 'result.txt'})
