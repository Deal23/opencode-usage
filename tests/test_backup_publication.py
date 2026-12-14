"""Publication and keep=1 rotation races on a disposable, two-generation ledger."""
from contextlib import closing, contextmanager
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from opencode_usage import core, safety


def move_stamp(path):
    s = path.stat()
    # Move beyond coarse filesystem timestamp resolution without sleeping.
    os.utime(path, ns=(s.st_atime_ns, s.st_mtime_ns + 4_000_000_000))


def change_payload(path):
    # Still a valid SQLite image of the same size, with the same schema/counts.
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('UPDATE usage SET input=input+1')
    move_stamp(path)


class BackupPublicationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / 'workspace'
        ledger = self.home / 'ledger.db'
        row = dict(zip(core.FIELDS, ('old', 's', 1000, 'p', 'model', 7, 2, 0, 0, 0, 0.25)))
        core.store([row], ledger)
        self.configure(False)
        self.old = safety.backup(self.home, 'old')
        self.old_pair = {p: p.read_bytes() for p in (self.old, self.old.with_suffix('.json'))}
        core.store([dict(row, message_id='new')], ledger)

    def configure(self, compressed):
        core.atomic_json(self.home / 'menu-config.json', {
            'compress_backups': compressed, 'device_name': 'Fixture-A'})

    def change_config(self, path):
        # Valid JSON, unchanged backup metadata, same file identity and size.
        sidecar = path.with_suffix('.json')
        data = sidecar.read_bytes()
        self.assertIn(b'Fixture-A', data)
        sidecar.write_bytes(data.replace(b'Fixture-A', b'Fixture-B'))
        move_stamp(sidecar)

    @contextmanager
    def after_published_hash(self, change, *, repeat=False):
        original = safety._sha256
        reads = []

        def hash_then_change(path):
            digest = original(path)
            # Ignore staging/expansion files and verification of the old victim.
            if path.parent == self.old.parent and path != self.old and path.suffix in ('.db', '.gz'):
                reads.append(path)
                if repeat:  # Guard inside the hook so an unbounded retry cannot hang the suite.
                    self.assertLessEqual(len(reads), 2, 'publication retried more than once')
                if repeat or len(reads) == 1:
                    change(path)
            return digest

        with patch.object(safety, '_sha256', hash_then_change):
            yield reads

    @contextmanager
    def after_victim_verified(self, change):
        original = safety.verify_backup
        changed = []

        def verify_then_change(path):
            report = original(path)
            if path == self.old and not changed:
                self.assertTrue(report['ok'] and report['checksum_ok'], report)
                self.assertTrue(all(p.is_file() for p in self.old_pair))
                current, = set(safety.backups(self.home)) - {self.old}
                changed.append(current)
                change(current)
            return report

        with patch.object(safety, 'verify_backup', verify_then_change):
            yield changed

    def assert_rotated(self, hook, suffix='.db'):
        with hook as seen:
            current = safety.backup(self.home, 'new', keep=1)
        self.assertIn(current, seen)
        self.assertTrue(current.name.endswith(suffix), current)
        self.assertEqual(safety.backups(self.home), [current])
        self.assertFalse(self.old.with_suffix('.json').exists())
        drill = safety.drill(self.home, current)
        self.assertEqual(drill['format'], 'sha256')  # Not a legacy sidecar-less restore.
        self.assertTrue(drill['checks']['content_match'])
        self.assertEqual(drill['counts']['usage'], 2)
        return len(seen)

    def assert_rejected(self, hook, reason=None):
        with hook as seen, self.assertRaises(ValueError) as error:
            safety.backup(self.home, 'new', keep=1)
        if reason:
            self.assertIn(reason, str(error.exception))
        self.assertTrue(seen, 'failure preceded the injected change')
        for path, before in self.old_pair.items():
            self.assertTrue(path.is_file(), f'pruned {path.name}')
            self.assertEqual(path.read_bytes(), before)
        report = safety.verify_backup(self.old)
        self.assertTrue(report['ok'], report)
        return len(seen)

    def test_stable_publication_needs_one_archive_read(self):
        with self.after_published_hash(lambda p: None) as reads:
            current = safety.backup(self.home, 'new', keep=2)  # No rotation reads.
        self.assertEqual(reads, [current])

    def test_plain_archive_stamp_moves_once(self):
        reads = self.assert_rotated(self.after_published_hash(move_stamp))
        self.assertGreaterEqual(reads, 2)

    def test_gzip_sidecar_stamp_moves_once(self):
        self.configure(True)
        hook = self.after_published_hash(lambda p: move_stamp(p.with_suffix('.json')))
        self.assertGreaterEqual(self.assert_rotated(hook, '.db.gz'), 2)

    def test_persistent_stamp_churn_stops_after_one_retry(self):
        reads = self.assert_rejected(self.after_published_hash(move_stamp, repeat=True), '时间戳持续变化')
        self.assertEqual(reads, 2)

    def test_payload_changed_after_first_hash(self):
        self.assert_rejected(self.after_published_hash(change_payload), 'SHA256')

    def test_full_sidecar_changed_after_first_hash(self):
        self.assert_rejected(self.after_published_hash(self.change_config), '配套 JSON')

    def test_sidecar_size_change_is_not_a_timestamp_retry(self):
        def grow_json(path):
            with path.with_suffix('.json').open('ab') as stream:
                stream.write(b' ')  # Same parsed JSON and archive SHA.
        self.assertEqual(self.assert_rejected(self.after_published_hash(grow_json)), 1)

    def test_byte_identical_replacement_is_not_a_timestamp_retry(self):
        replaced = []
        def replace(path):
            duplicate = self.home / 'replacement.db'
            shutil.copy2(path, duplicate)
            if path.samefile(duplicate):
                self.skipTest('temporary filesystem does not expose distinct file IDs')
            duplicate.replace(path)
            replaced.append(path)
            move_stamp(path)
        self.assertEqual(self.assert_rejected(self.after_published_hash(replace), '替换'), 1)
        self.assertTrue(replaced[0].is_file())  # Not ours to unlink, even if byte-identical.
        self.assertTrue(replaced[0].with_suffix('.json').is_file())

    def test_new_empty_wal_is_not_a_timestamp_retry(self):
        hook = self.after_published_hash(lambda p: Path(str(p) + '-wal').touch(exist_ok=False))
        self.assertEqual(self.assert_rejected(hook, '辅助文件'), 1)

    def test_failure_keeps_main_db_and_external_rollback_journal_together(self):
        touched = []
        def attach(path):
            Path(str(path) + '-journal').write_bytes(b'synthetic external journal')
            touched.append(path)
        self.assertEqual(self.assert_rejected(self.after_published_hash(attach), '回滚日志'), 1)
        self.assertTrue(touched[0].is_file())
        self.assertTrue(touched[0].with_suffix('.json').is_file())
        self.assertEqual(Path(str(touched[0]) + '-journal').read_bytes(), b'synthetic external journal')

    def test_current_stamp_moves_after_victim_verification(self):
        self.assert_rotated(self.after_victim_verified(move_stamp))

    def test_current_payload_changes_after_victim_verification(self):
        self.assert_rejected(self.after_victim_verified(change_payload))

    def test_current_config_changes_after_victim_verification(self):
        self.assert_rejected(self.after_victim_verified(self.change_config))


if __name__ == '__main__':
    unittest.main()
