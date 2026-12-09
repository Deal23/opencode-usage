from contextlib import closing
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from opencode_usage import core, safety


def row(message_id='message-1', input_tokens=5):
    return dict(zip(core.FIELDS, (
        message_id, 'session-1', 1000, 'provider', 'model',
        input_tokens, 2, 0, 0, 0, 0.25)))


class BackupVerificationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name)/'workspace'
        self.home.mkdir()
        self.ledger = self.home/'ledger.db'
        self.rows = [row(), row('message-2', 7)]
        core.store(self.rows, self.ledger, sources={
            item['message_id']: [{'id': 'device', 'name': 'Device'}]
            for item in self.rows})
        core.atomic_json(self.home/'menu-config.json', {
            'device_name': 'Backup Test', 'backup_keep': 5})

    def backup(self, reason='test'):
        return safety.backup(self.home, reason)

    def metadata(self, path):
        return json.loads(path.with_suffix('.json').read_text(encoding='utf-8'))[safety._BACKUP_METADATA]

    def write_metadata(self, path, metadata):
        sidecar = path.with_suffix('.json')
        value = json.loads(sidecar.read_text(encoding='utf-8'))
        value[safety._BACKUP_METADATA] = metadata
        sidecar.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')

    def update_checksum(self, path):
        metadata = self.metadata(path)
        metadata['sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
        self.write_metadata(path, metadata)

    def input_value(self):
        with closing(core.readonly(self.ledger)) as connection:
            return connection.execute(
                "SELECT input FROM usage WHERE message_id='message-1'").fetchone()[0]

    def change_current_ledger(self):
        with closing(core.connect(self.ledger)) as connection, connection:
            connection.execute("UPDATE usage SET input=999999 WHERE message_id='message-1'")

    def test_new_backup_has_sha256_counts_and_verifies(self):
        selected = self.backup()
        metadata = self.metadata(selected)
        self.assertEqual(metadata['format'], safety.BACKUP_FORMAT)
        self.assertEqual(metadata['version'], safety.BACKUP_VERSION)
        self.assertEqual(metadata['sha256'], hashlib.sha256(selected.read_bytes()).hexdigest())
        self.assertEqual(metadata['counts'], {
            'usage': 2, 'message_sources': 2, 'session_meta': 0, 'reference_costs': 0})
        sidecar = json.loads(selected.with_suffix('.json').read_text(encoding='utf-8'))
        self.assertEqual(sidecar['device_name'], 'Backup Test')

        report = safety.verify_backup(selected)
        self.assertTrue(report['ok'], report)
        self.assertEqual(report['format'], 'sha256')
        self.assertTrue(report['checksum_ok'])
        self.assertTrue(report['integrity_ok'])
        self.assertTrue(report['schema_ok'])
        self.assertTrue(report['counts_ok'])
        self.assertEqual(report['counts'], metadata['counts'])

        self.change_current_ledger()
        safety.restore(self.home, selected)
        self.assertEqual(self.input_value(), 5)

    def test_backup_without_config_still_gets_checksum_sidecar(self):
        (self.home/'menu-config.json').unlink()
        selected = self.backup('no-config')
        self.assertTrue(selected.with_suffix('.json').is_file())
        self.assertTrue(safety.verify(selected)['ok'])

    def test_legacy_config_only_and_missing_sidecars_remain_restorable(self):
        for missing_sidecar in (False, True):
            with self.subTest(missing_sidecar=missing_sidecar):
                selected = self.backup(f'legacy-{missing_sidecar}')
                if missing_sidecar:
                    selected.with_suffix('.json').unlink()
                else:
                    sidecar = selected.with_suffix('.json')
                    value = json.loads(sidecar.read_text(encoding='utf-8'))
                    value.pop(safety._BACKUP_METADATA)
                    sidecar.write_text(json.dumps(value), encoding='utf-8')
                report = safety.verify(selected)
                self.assertTrue(report['ok'], report)
                self.assertEqual(report['format'], 'legacy')
                self.assertIsNone(report['checksum_ok'])
                self.assertTrue(report['integrity_ok'])
                self.assertTrue(report['schema_ok'])
                self.assertTrue(report['counts_ok'])
                self.change_current_ledger()
                safety.restore(self.home, selected)
                self.assertEqual(self.input_value(), 5)

    def test_legacy_backup_without_optional_tables_verifies(self):
        selected = self.backup('legacy-minimal')
        sidecar = selected.with_suffix('.json')
        value = json.loads(sidecar.read_text(encoding='utf-8'))
        value.pop(safety._BACKUP_METADATA)
        sidecar.write_text(json.dumps(value), encoding='utf-8')
        with closing(sqlite3.connect(selected)) as connection, connection:
            connection.execute('DROP TABLE message_sources')
        report = safety.verify(selected)
        self.assertTrue(report['ok'], report)
        self.assertEqual(report['counts']['message_sources'], 0)
        self.change_current_ledger()
        safety.restore(self.home, selected)
        self.assertEqual(self.input_value(), 5)

    def test_tampered_backup_fails_checksum_and_restore_is_fail_closed(self):
        selected = self.backup()
        with selected.open('ab') as stream:
            stream.write(b'tampered')
        before = self.ledger.read_bytes()
        report = safety.verify(selected)
        self.assertFalse(report['ok'])
        self.assertFalse(report['checksum_ok'])
        self.assertIn('校验和', report['error'])
        with self.assertRaisesRegex(ValueError, '校验和'):
            safety.restore(self.home, selected)
        self.assertEqual(self.ledger.read_bytes(), before)

    def test_failed_restore_never_prunes_the_selected_backup(self):
        core.atomic_json(self.home / 'menu-config.json', {'backup_keep': 1})
        selected = self.backup()
        before = self.ledger.read_bytes()
        real_replace = os.replace

        def fail_ledger_replace(source, destination):
            if Path(destination) == self.ledger:
                raise OSError('simulated publish failure')
            return real_replace(source, destination)

        with patch.object(safety.os, 'replace', side_effect=fail_ledger_replace):
            with self.assertRaisesRegex(OSError, 'simulated publish failure'):
                safety.restore(self.home, selected)
        self.assertTrue(selected.is_file())
        self.assertEqual(self.ledger.read_bytes(), before)

    def test_restore_recovers_from_valid_sqlite_with_invalid_schema(self):
        selected = self.backup()
        with closing(sqlite3.connect(self.ledger)) as connection, connection:
            connection.execute('DROP TABLE usage')
        quarantined = safety.restore(self.home, selected)
        self.assertTrue(Path(quarantined).is_file())
        self.assertEqual(self.input_value(), 5)
        self.assertTrue(safety.verify(selected)['ok'])

    @unittest.skipIf(os.name == 'nt', 'POSIX permission bits are not portable')
    def test_quarantined_corrupt_ledger_keeps_private_permissions(self):
        selected = self.backup()
        os.chmod(self.ledger, 0o600)
        self.ledger.write_bytes(b'corrupt ledger')
        quarantined = safety.restore(self.home, selected)
        self.assertEqual(Path(quarantined).stat().st_mode & 0o777, 0o600)

    def test_malformed_optional_table_fails_schema_verification(self):
        selected = self.backup()
        with closing(sqlite3.connect(selected)) as connection, connection:
            connection.execute('CREATE TABLE reference_costs (message_id TEXT)')
        self.update_checksum(selected)
        report = safety.verify(selected)
        self.assertFalse(report['ok'])
        self.assertTrue(report['checksum_ok'])
        self.assertFalse(report['schema_ok'])

    def test_corrupt_backup_fails_integrity_even_with_matching_checksum(self):
        selected = self.backup()
        selected.write_bytes(b'this is not a sqlite database')
        self.update_checksum(selected)
        before = self.ledger.read_bytes()
        report = safety.verify(selected)
        self.assertFalse(report['ok'])
        self.assertTrue(report['checksum_ok'])
        self.assertFalse(report['integrity_ok'])
        with self.assertRaisesRegex(ValueError, '备份验证失败'):
            safety.restore(self.home, selected)
        self.assertEqual(self.ledger.read_bytes(), before)

    def test_schema_and_count_mismatches_fail_closed(self):
        selected = self.backup('schema')
        with closing(sqlite3.connect(selected)) as connection, connection:
            connection.execute('DROP TABLE usage')
            connection.execute('CREATE TABLE usage (message_id TEXT)')
        self.update_checksum(selected)
        report = safety.verify(selected)
        self.assertFalse(report['ok'])
        self.assertTrue(report['integrity_ok'])
        self.assertFalse(report['schema_ok'])
        before = self.ledger.read_bytes()
        with self.assertRaisesRegex(ValueError, '备份验证失败'):
            safety.restore(self.home, selected)
        self.assertEqual(self.ledger.read_bytes(), before)

        selected = self.backup('counts')
        metadata = self.metadata(selected)
        metadata['counts']['usage'] += 1
        self.write_metadata(selected, metadata)
        report = safety.verify(selected)
        self.assertFalse(report['ok'])
        self.assertTrue(report['checksum_ok'])
        self.assertTrue(report['integrity_ok'])
        self.assertTrue(report['schema_ok'])
        self.assertFalse(report['counts_ok'])
        with self.assertRaisesRegex(ValueError, '备份验证失败'):
            safety.restore(self.home, selected)
        self.assertEqual(self.ledger.read_bytes(), before)

    def test_batch_verification_reports_bad_sidecar_without_skipping_others(self):
        broken = self.backup('broken-sidecar')
        valid = self.backup('valid-sidecar')
        broken.with_suffix('.json').write_text('not json', encoding='utf-8')
        reports = safety.verify_all(self.home)
        by_name = {Path(item['path']).name: item for item in reports}
        self.assertFalse(by_name[broken.name]['ok'])
        self.assertTrue(by_name[valid.name]['ok'])

    def test_missing_backup_is_reported_and_rejected(self):
        missing = self.home/'backups'/'auto-missing.db'
        report = safety.verify(missing)
        self.assertFalse(report['ok'])
        self.assertIn('不存在', report['error'])
        before = self.ledger.read_bytes()
        with self.assertRaises(ValueError):
            safety.restore(self.home, missing)
        self.assertEqual(self.ledger.read_bytes(), before)
        self.assertEqual(safety.verify_all(self.home), [])

    def test_restore_drill_uses_temporary_workspace_and_preserves_source(self):
        first = self.backup('first')
        self.change_current_ledger()
        latest = self.backup('latest')
        tracked = [self.ledger, first, latest,
                   first.with_suffix('.json'), latest.with_suffix('.json')]
        before = {path: path.read_bytes() for path in tracked}
        result = safety.drill(self.home)
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['backup'], latest.name)
        self.assertEqual(result['counts']['usage'], 2)
        self.assertEqual(result['counts']['message_sources'], 2)
        self.assertTrue(all(result['checks'].values()))
        self.assertTrue(result['temporary_workspace_removed'])
        self.assertEqual({path: path.read_bytes() for path in tracked}, before)
        self.assertEqual(self.input_value(), 999999)

    def test_drill_rejects_a_tampered_latest_backup(self):
        selected = self.backup()
        with selected.open('ab') as stream:
            stream.write(b'tampered')
        before = self.ledger.read_bytes()
        with self.assertRaisesRegex(ValueError, '备份验证失败'):
            safety.drill(self.home)
        self.assertEqual(self.ledger.read_bytes(), before)

    def invoke_cli(self, *arguments):
        output = io.StringIO()
        with patch.object(sys, 'argv', ['ocusage', 'backup', *arguments]), patch('sys.stdout', output):
            result = core.main()
        self.assertIsNone(result)
        return json.loads(output.getvalue())

    def test_backup_cli_list_verify_and_drill(self):
        selected = self.backup()
        listed = self.invoke_cli('list', '--workspace', str(self.home), '--json')
        self.assertTrue(listed['ok'])
        self.assertEqual([item['name'] for item in listed['backups']], [selected.name])
        self.assertFalse((self.home/'.ocusage.lock').exists())

        verified = self.invoke_cli('verify', '--workspace', str(self.home), '--json')
        self.assertTrue(verified['ok'])
        self.assertTrue(verified['backups'][0]['checksum_ok'])

        drilled = self.invoke_cli('drill', '--workspace', str(self.home), '--json')
        self.assertTrue(drilled['ok'])
        self.assertTrue(drilled['checks']['content_match'])

    def test_backup_cli_verify_failure_exits_nonzero_with_json(self):
        selected = self.backup()
        with selected.open('ab') as stream:
            stream.write(b'tampered')
        output = io.StringIO()
        with patch.object(sys, 'argv', [
                'ocusage', 'backup', 'verify', '--workspace', str(self.home), '--json']), \
                patch('sys.stdout', output), self.assertRaises(SystemExit) as raised:
            core.main()
        self.assertEqual(raised.exception.code, 1)
        result = json.loads(output.getvalue())
        self.assertFalse(result['ok'])
        self.assertFalse(result['backups'][0]['checksum_ok'])

    def test_backup_cli_drill_failure_still_emits_json(self):
        empty = self.home.parent / 'empty-workspace'
        empty.mkdir()
        output = io.StringIO()
        with patch.object(sys, 'argv', [
                'ocusage', 'backup', 'drill', '--workspace', str(empty), '--json']), \
                patch('sys.stdout', output), self.assertRaises(SystemExit) as raised:
            core.main()
        self.assertEqual(raised.exception.code, 1)
        result = json.loads(output.getvalue())
        self.assertFalse(result['ok'])
        self.assertIn('没有可用的自动备份', result['error'])

    def test_restore_drill_script_is_synthetic_and_isolated(self):
        repository = Path(__file__).resolve().parents[1]
        script = repository/'scripts'/'backup_restore_drill.py'
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fake_home = root/'home'
            fake_home.mkdir()
            real_workspace = root/'real-workspace'
            real_workspace.mkdir()
            core.store([row('real-sentinel', 42)], real_workspace/'ledger.db')
            core.atomic_json(fake_home/'.config/ocusage/workspace.json', {
                'workspace': str(real_workspace)})
            temporary_files = root/'temporary-files'
            temporary_files.mkdir()

            def snapshot():
                return {
                    str(path.relative_to(root)): path.read_bytes()
                    for path in root.rglob('*') if path.is_file()
                }

            before = snapshot()
            environment = os.environ.copy()
            environment.update({
                'HOME': str(fake_home),
                'USERPROFILE': str(fake_home),
                'TMPDIR': str(temporary_files),
                'PYTHONPATH': str(repository/'src'),
            })
            completed = subprocess.run(
                [sys.executable, str(script), '--json'], cwd=root,
                env=environment, capture_output=True, text=True)
            self.assertEqual(completed.returncode, 0, completed.stderr + completed.stdout)
            result = json.loads(completed.stdout)
            self.assertTrue(result['ok'], result)
            self.assertTrue(result['source_workspace_unchanged'])
            self.assertEqual(result['counts']['usage'], 2)
            self.assertEqual(result['counts']['message_sources'], 2)
            self.assertEqual(snapshot(), before)


if __name__ == '__main__':
    unittest.main()
