from contextlib import closing
import errno
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from opencode_usage import backup_gzip, core, safety


MIB = 1024 * 1024
KEY = '_ocusage_backup'


def sha(data):
    return hashlib.sha256(data).hexdigest()


class BackupGzipTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root/'workspace'
        self.folder = self.home/'backups'
        self.config = self.home/'menu-config.json'
        self.ledger = self.home/'ledger.db'
        self.row = dict(zip(core.FIELDS, ('m', 's', 1000, 'p', 'model', 9, 2, 0, 0, 0, 0.2)))
        core.store([self.row], self.ledger, {'m': [{'id': 'd', 'name': 'Device'}]})
        self.configure(True)

    def configure(self, enabled, **options):
        core.atomic_json(self.config, dict(compress_backups=enabled, device_name='Test', **options))

    def backup(self, reason='test', **options):
        return safety.backup(self.home, reason, **options)

    def sidecar(self, path):
        return json.loads(path.with_suffix('.json').read_text(encoding='utf-8'))

    def snapshot(self):
        return {p.relative_to(self.home): p.read_bytes() if p.is_file() else None
                for p in self.home.rglob('*')}

    def rejected(self, path):
        before = self.snapshot()
        report = safety.verify(path)
        self.assertFalse(report['ok'], report)
        with self.assertRaises(ValueError):
            safety.restore(self.home, path)
        self.assertEqual(self.snapshot(), before)
        return report

    def test_wal_snapshot_frozen_costs_and_mixed_latest_drill_restore(self):
        self.configure(False)
        plain = self.backup('plain')
        self.configure(True)
        with closing(sqlite3.connect(self.ledger)) as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('PRAGMA wal_autocheckpoint=0')
            with db:
                core.store([dict(self.row, message_id='wal')], self.ledger, connection=db)
                core.metadata_schema(db)
                db.execute("INSERT INTO session_meta(session_id,title) VALUES ('s','Synthetic')")
                db.execute('CREATE TABLE reference_costs(message_id TEXT PRIMARY KEY, cost_cny REAL, '
                           'source TEXT, calculated_at TEXT)')
                db.execute("INSERT INTO reference_costs VALUES ('wal', 1.23, 'frozen', 'original')")
            # Prove the added message is *not* in the live main file alone.
            with closing(sqlite3.connect(self.ledger.as_uri() + '?immutable=1', uri=True)) as main_only:
                self.assertEqual(main_only.execute('SELECT COUNT(*) FROM usage').fetchone()[0], 1)
            selected = self.backup('wal')
            self.assertEqual(db.execute('PRAGMA journal_mode').fetchone(), ('wal',))
        self.assertTrue(selected.name.endswith('.db.gz'))
        self.assertEqual(selected.with_suffix('.json').suffixes[-2:], ['.db', '.json'])
        raw = gzip.decompress(selected.read_bytes())
        self.assertTrue(raw.startswith(b'SQLite format 3\x00'))
        self.assertEqual(raw[18:20], b'\x01\x01')  # Portable standalone read/write mode, no WAL required.
        metadata = self.sidecar(selected)[KEY]
        self.assertEqual(metadata, dict(format=safety.BACKUP_FORMAT, version=2, compression='gzip',
            filename=selected.name, sha256=sha(selected.read_bytes()), bytes=selected.stat().st_size,
            uncompressed_sha256=sha(raw), uncompressed_bytes=len(raw),
            counts={'usage': 2, 'message_sources': 1, 'session_meta': 1, 'reference_costs': 1}))
        self.assertTrue(self.sidecar(selected)['compress_backups'])
        if os.name != 'nt':
            for path in (selected, selected.with_suffix('.json')):
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)

        self.configure(False, device='current-device', exchange='/synthetic/new-exchange')
        owner = self.home/'workspace-owner.json'
        core.atomic_json(owner, {'id': 'current-device'})
        core.store([dict(self.row, message_id='wal', input=100)], self.ledger)
        self.assertEqual(safety.backups(self.home), [selected, plain])
        reports = safety.verify_all(self.home)
        self.assertEqual([r['compression'] for r in reports], ['gzip', 'none'])
        self.assertTrue(all(r['ok'] and r['checksum_ok'] for r in reports), reports)
        self.assertEqual(reports[0]['uncompressed_sha256'], metadata['uncompressed_sha256'])
        before = self.snapshot()
        drill = safety.drill(self.home)
        self.assertEqual(drill['backup'], selected.name)
        self.assertTrue(all(drill['checks'].values()))
        self.assertEqual(self.snapshot(), before)

        previous = safety.restore(self.home, None)
        self.assertEqual(previous.suffix, '.db')  # Current setting, not the archived config.
        self.assertEqual(self.config.read_bytes(), before[self.config.relative_to(self.home)])
        self.assertEqual(owner.read_bytes(), before[owner.relative_to(self.home)])
        with closing(core.readonly(self.ledger)) as db:
            self.assertEqual(db.execute("SELECT input FROM usage WHERE message_id='wal'").fetchone(), (9,))
            self.assertEqual(db.execute('SELECT * FROM reference_costs').fetchone(), ('wal', 1.23, 'frozen', 'original'))
            self.assertEqual(db.execute('SELECT title FROM session_meta').fetchone(), ('Synthetic',))
        self.assertTrue(safety.verify(previous)['ok'])

    def test_sidecar_names_cannot_collide_or_downgrade_to_plain_legacy(self):
        # Same timestamp, reason, UUID: only the transport suffix differs.
        from datetime import datetime, timezone
        with patch.object(safety, 'datetime') as clock, patch.object(safety, 'uuid4') as uuid:
            clock.now.return_value = datetime(2025, 1, 1, tzinfo=timezone.utc)
            uuid.return_value.hex = 'abcdef01'
            core.atomic_json(self.config, {'compress_exports': True, 'compress_snapshots': True})
            plain = self.backup()  # Default is independent of snapshot settings.
            self.configure(True)
            selected = self.backup()
            before = self.snapshot()
            with self.assertRaisesRegex(ValueError, '已存在'):
                self.backup()
            self.assertEqual(self.snapshot(), before)
        self.assertEqual(selected.name, plain.name + '.gz')
        self.assertNotEqual(plain.with_suffix('.json'), selected.with_suffix('.json'))
        self.assertEqual(self.sidecar(plain)[KEY]['version'], 1)
        selected.with_suffix('.json').unlink()
        self.rejected(selected)
        core.atomic_json(plain.with_suffix('.json'), {'device_name': 'legacy'})
        self.assertEqual(safety.verify(plain)['format'], 'legacy')
        self.assertTrue(safety.verify(plain)['ok'])
        reports = {Path(r['path']): r for r in safety.verify_all(self.home)}
        self.assertFalse(reports[selected]['ok'])
        self.assertTrue(reports[plain]['ok'])
        with self.assertRaises(ValueError):  # Broken latest is not silently skipped.
            safety.drill(self.home)

    def test_invalid_configuration_and_separate_positive_limit(self):
        with patch.dict(os.environ):
            os.environ.pop('OCU_MAX_BACKUP_MIB', None)
            self.assertEqual(backup_gzip.limit_bytes(), 8192 * MIB)
        for value in ('true', 1, 0, None, []):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'compress_backups'):
                self.configure(value)
                self.backup()
        self.assertFalse(self.folder.exists())
        self.configure(True)
        with patch.dict(os.environ, OCU_MAX_GZIP_MIB='invalid-snapshot-budget'):
            selected = self.backup()
            self.assertTrue(safety.verify(selected)['ok'])
        for value in ('', '0', '-1', '1.5', 'x'):
            with self.subTest(limit=value), patch.dict(os.environ, OCU_MAX_BACKUP_MIB=value):
                self.configure(True)
                before = self.snapshot()
                with self.assertRaisesRegex(ValueError, 'OCU_MAX_BACKUP_MIB'):
                    self.backup()
                self.assertEqual(self.snapshot(), before)
                self.assertIn('OCU_MAX_BACKUP_MIB', self.rejected(selected)['error'])
                self.configure(False)
                self.assertTrue(safety.verify(self.backup())['ok'])

    def test_gzip_needs_well_typed_v2_metadata_and_matching_hashes_sizes_counts(self):
        selected = self.backup()
        sidecar = selected.with_suffix('.json')
        value = self.sidecar(selected)
        for data in (b'', b'[]', b'not json', b'{}', b'{"_ocusage_backup":null}'):
            with self.subTest(sidecar=data):
                sidecar.write_bytes(data)
                self.rejected(selected)
        for key, wrong in (('version', 1), ('compression', 'none'), ('filename', 'manual.db.gz'),
                           ('bytes', True), ('bytes', 42), ('uncompressed_bytes', 0),
                           ('uncompressed_bytes', value[KEY]['uncompressed_bytes'] - 1),
                           ('uncompressed_bytes', value[KEY]['uncompressed_bytes'] + 1),
                           ('sha256', '0' * 64), ('uncompressed_sha256', '0' * 64),
                           ('uncompressed_sha256', 'not-a-hash'), ('counts', {'usage': 1}),
                           ('counts', dict(value[KEY]['counts'], usage=True)),
                           ('counts', dict(value[KEY]['counts'], usage=2))):
            with self.subTest(key=key, wrong=wrong):
                core.atomic_json(sidecar, {KEY: dict(value[KEY], **{key: wrong})})
                self.rejected(selected)

    def test_crc_truncation_sqlite_integrity_and_schema_despite_matching_hashes(self):
        selected = self.backup()
        good = selected.read_bytes()
        raw = gzip.decompress(good)
        db = self.root/'wrong.db'
        db.write_bytes(raw)
        with closing(sqlite3.connect(db)) as connection, connection:
            connection.execute('DROP TABLE usage')
        value = self.sidecar(selected)
        for artifact, expanded, check in (
            (good[:-8] + bytes([good[-8] ^ 1]) + good[-7:], raw, 'checksum_ok'),
            (good[:-1], raw, 'checksum_ok'), (b'not gzip', raw, 'checksum_ok'),
            (gzip.compress(b'not SQLite'), b'not SQLite', 'integrity_ok'),
            (gzip.compress(db.read_bytes()), db.read_bytes(), 'schema_ok'),
        ):
            with self.subTest(check=check):
                selected.write_bytes(artifact)
                value[KEY].update(sha256=sha(artifact), bytes=len(artifact),
                                  uncompressed_sha256=sha(expanded), uncompressed_bytes=len(expanded))
                core.atomic_json(selected.with_suffix('.json'), value)
                self.assertIs(self.rejected(selected)[check], False)

    def test_write_read_and_forged_size_are_bounded(self):
        prior = self.backup()
        with closing(sqlite3.connect(self.ledger)) as db, db:
            db.execute('CREATE TABLE padding(data BLOB)')
            db.execute('INSERT INTO padding VALUES (zeroblob(?))', (MIB + MIB // 2,))
        # No gzip payload transfer may call read(-1) or write the whole SQLite DB.
        read, write = gzip.GzipFile.read, gzip.GzipFile.write
        def bounded_read(stream, n=-1):
            self.assertTrue(0 < n <= MIB)
            return read(stream, n)
        def bounded_write(stream, chunk):
            self.assertLessEqual(len(chunk), MIB)
            return write(stream, chunk)
        with patch.object(gzip.GzipFile, 'read', bounded_read), patch.object(gzip.GzipFile, 'write', bounded_write), \
                patch.dict(os.environ, OCU_MAX_BACKUP_MIB='2'):
            selected = self.backup()
            self.assertTrue(safety.verify(selected)['ok'])
            safety.restore(self.home, selected)
        with patch.dict(os.environ, OCU_MAX_BACKUP_MIB='1'):
            before = self.snapshot()
            with self.assertRaisesRegex(ValueError, 'OCU_MAX_BACKUP_MIB'):
                self.backup(keep=1)
            self.assertEqual(self.snapshot(), before)
            self.assertIn('OCU_MAX_BACKUP_MIB', self.rejected(selected)['error'])
            value = self.sidecar(selected)
            # A lying sidecar can't authorize expansion past the actual budget.
            value[KEY]['uncompressed_bytes'] = MIB
            core.atomic_json(selected.with_suffix('.json'), value)
            self.assertIn('OCU_MAX_BACKUP_MIB', self.rejected(selected)['error'])
            self.assertTrue(safety.verify(prior)['ok'])

    def test_wrong_but_valid_archive_is_rejected_before_publication(self):
        self.backup()
        before = self.snapshot()
        compress = backup_gzip.compress
        def substitute(image, archive, size, limit):
            other = image.with_name('different.db')
            shutil.copyfile(image, other)
            with closing(sqlite3.connect(other)) as db, db:
                db.execute('UPDATE usage SET input=input+1')  # Same schema, size, counts.
            return compress(other, archive, size, limit)
        with patch.object(backup_gzip, 'compress', side_effect=substitute), \
                patch.object(safety.os, 'replace', side_effect=AssertionError('published before verification')), \
                self.assertRaisesRegex(ValueError, 'SHA256'):
            self.backup(keep=1)
        self.assertEqual(self.snapshot(), before)

    def test_enospc_failed_sidecar_and_damaged_publication_never_prune(self):
        self.backup()
        before = self.snapshot()
        replace = os.replace
        def fail_sidecar(src, dest):
            if Path(dest).suffix == '.json':
                raise OSError(errno.ENOSPC, 'disk full')
            return replace(src, dest)
        def damage_archive(src, dest):
            replace(src, dest)
            if Path(dest).suffix == '.gz':
                Path(dest).write_bytes(b'damaged during publication')
        for mock, error in (
            (patch.object(safety.os, 'fsync', side_effect=OSError(errno.ENOSPC, 'disk full')), OSError),
            (patch.object(safety.os, 'replace', side_effect=fail_sidecar), OSError),
            (patch.object(safety.os, 'replace', side_effect=damage_archive), ValueError),
        ):
            with mock, self.assertRaises(error):
                self.backup(keep=1)
            self.assertEqual(self.snapshot(), before)

    def test_rotation_uses_only_valid_owned_pairs_keeps_current_and_protected(self):
        protected = self.backup('protected')
        gzip_victim = self.backup('victim')
        self.configure(False)
        plain_victim = self.backup('victim')
        keeper = self.backup('keep')
        self.configure(True)
        missing = self.backup('missing', keep=50)
        missing.with_suffix('.json').unlink()
        broken = self.backup('broken', keep=50)
        broken.write_bytes(b'corrupt')
        malformed = self.backup('malformed', keep=50)
        malformed.with_suffix('.json').write_text('not JSON')
        unknowns = [missing, broken, broken.with_suffix('.json'), malformed, malformed.with_suffix('.json')]
        for name in ('mine.db.gz', 'auto-not-generated.db.gz', 'auto-20991231T235959000000Z-manual-deadbeef.db.gz'):
            path = self.folder/name
            shutil.copyfile(protected, path)
            shutil.copyfile(protected.with_suffix('.json'), path.with_suffix('.json'))
            unknowns.extend([path, path.with_suffix('.json')])
        before = {p: p.read_bytes() for p in unknowns}
        new = self.backup(keep=2, protect=protected)
        self.assertEqual({p: p.read_bytes() for p in unknowns}, before)
        self.assertFalse(missing.with_suffix('.json').exists())
        for path in (new, protected, keeper):
            self.assertTrue(safety.verify(path)['ok'])
        for path in (gzip_victim, plain_victim):
            self.assertFalse(path.exists())
            self.assertFalse(path.with_suffix('.json').exists())

    def test_retention_checks_cold_legacy_and_deletions_not_warm_or_manual_files(self):
        self.configure(False)
        plain_victim = self.backup('old')
        # A real pre-0.2.6 name and config-only sidecar, newer by filename
        # than the just-created backup (e.g. after a system clock adjustment).
        legacy = self.folder/'auto-20991231T235959000000Z-test.db'
        shutil.copyfile(plain_victim, legacy)
        core.atomic_json(legacy.with_suffix('.json'), {'device_name': 'Legacy'})
        manual = self.folder/'auto-personal.db'
        shutil.copyfile(plain_victim, manual)
        shutil.copyfile(plain_victim.with_suffix('.json'), manual.with_suffix('.json'))
        self.configure(True)
        gzip_victim = self.backup('older', keep=50)
        kept = self.backup('newer', keep=50)
        self.configure(False)
        with patch.object(safety, 'verify_backup', wraps=safety.verify_backup) as verified, \
                patch.object(backup_gzip, 'expand', wraps=backup_gzip.expand) as expanded:
            current = self.backup(keep=3)
        self.assertEqual([c.args[0] for c in verified.call_args_list], [legacy, gzip_victim, plain_victim])
        self.assertEqual([c.args[0] for c in expanded.call_args_list], [gzip_victim])
        self.assertEqual(set(safety.backups(self.home)), {current, legacy, kept, manual})
        self.assertEqual(self.sidecar(manual)[KEY]['sha256'], sha(manual.read_bytes()))
        # In particular auto-personal.db is never deleted, even past the quota.
        self.backup(keep=1)
        self.assertTrue(manual.is_file())
        self.assertTrue(manual.with_suffix('.json').is_file())

    def test_truncated_plain_keeper_cannot_displace_good_gzip(self):
        good = self.backup('A')
        self.configure(False)
        broken = self.backup('B')
        header = broken.read_bytes()[:16]
        self.assertEqual(header, b'SQLite format 3\x00')
        broken.write_bytes(header)  # Leave B's genuine v1 metadata untouched.
        protected_bytes = {p: p.read_bytes() for db in (good, broken) for p in (db, db.with_suffix('.json'))}
        current = self.backup('C', keep=2)
        self.assertEqual({p: p.read_bytes() for p in protected_bytes}, protected_bytes)
        self.assertFalse(safety.verify(broken)['ok'])
        for path in (good, current):
            self.assertTrue(safety.verify(path)['ok'])

    def test_gzip_keeper_with_wrong_counts_cannot_displace_good_plain(self):
        self.configure(False)
        good = self.backup('A')
        self.configure(True)
        broken = self.backup('B')
        value = self.sidecar(broken)
        state = safety._archive_state
        verified_state = state(broken)
        self.assertEqual(value[KEY]['sha256'], sha(broken.read_bytes()))
        value[KEY]['counts']['usage'] += 1
        sidecar = broken.with_suffix('.json')
        before = sidecar.stat()
        sidecar.write_text(json.dumps(value, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
        os.utime(sidecar, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(sidecar.stat().st_size, before.st_size)
        protected_bytes = {p: p.read_bytes() for db in (good, broken) for p in (db, db.with_suffix('.json'))}
        # Model a filesystem that even returns the old change timestamp.
        with patch.object(safety, '_archive_state', side_effect=lambda p: verified_state if p == broken else state(p)):
            current = self.backup('C', keep=2)
        self.assertEqual({p: p.read_bytes() for p in protected_bytes}, protected_bytes)
        self.assertIs(safety.verify(broken)['counts_ok'], False)
        for path in (good, current):
            self.assertTrue(safety.verify(path)['ok'])

    def test_same_stat_artifact_corruption_cannot_reuse_a_verified_keeper(self):
        self.configure(False)
        good = self.backup('A')
        self.configure(True)
        broken = self.backup('B')
        state = safety._archive_state
        verified_state = state(broken)
        damaged = bytearray(broken.read_bytes())
        damaged[-8] ^= 1
        broken.write_bytes(damaged)  # Same byte count, original v2 sidecar.
        self.configure(False)
        with patch.object(safety, '_archive_state', side_effect=lambda p: verified_state if p == broken else state(p)), \
                patch.object(backup_gzip, 'expand', side_effect=AssertionError('artifact SHA alone detects corruption')):
            current = self.backup('C', keep=2)
        self.assertEqual(broken.read_bytes(), damaged)
        self.assertFalse(safety.verify(broken)['ok'])
        for path in (good, current):
            self.assertTrue(safety.verify(path)['ok'])

    def test_cold_keeper_expands_once_then_unchanged_rotations_use_verified_stamp(self):
        from datetime import datetime, timezone
        self.configure(False)
        oldest = self.backup('old')
        self.configure(True)
        # This keeper outranks both forthcoming plain backups, so the second
        # rotation must decide whether the *same* gzip can authorize pruning.
        with patch.object(safety, 'datetime') as clock:
            clock.now.return_value = datetime(2099, 1, 1, tzinfo=timezone.utc)
            keeper = self.backup('keep')
        self.configure(False)
        with patch.dict(safety._VERIFIED_KEEPERS, clear=True), \
                patch.object(backup_gzip, 'expand', wraps=backup_gzip.expand) as expanded:
            first = self.backup('first', keep=2)
            self.assertFalse(oldest.exists())
            self.assertEqual([c.args[0] for c in expanded.call_args_list], [keeper])
            latest = self.backup('second', keep=2)
            self.assertFalse(first.exists())
            self.assertEqual([c.args[0] for c in expanded.call_args_list], [keeper])
        self.assertEqual(set(safety.backups(self.home)), {keeper, latest})

    def test_reuse_cache_is_positive_process_local_and_still_hashes_artifact(self):
        selected = self.backup()
        real_verify = safety._verify_backup
        failed = dict(ok=False, error='simulated verification failure')
        with patch.dict(safety._VERIFIED_KEEPERS, clear=True):
            with patch.object(safety, '_verify_backup', side_effect=[failed, real_verify(selected)]) as verified:
                self.assertFalse(safety.reuse_verified_backup(selected))
                self.assertTrue(safety.reuse_verified_backup(selected))
            self.assertEqual(verified.call_count, 2)
            with patch.object(safety, '_verify_backup', wraps=real_verify) as verified, \
                    patch.object(safety, '_sha256', wraps=safety._sha256) as hashed:
                self.assertTrue(safety.reuse_verified_backup(selected))
            verified.assert_not_called()
            hashed.assert_called_once_with(selected)
            safety._VERIFIED_KEEPERS.clear()  # A new process starts with no proof.
            with patch.object(safety, '_verify_backup', wraps=real_verify) as verified:
                self.assertTrue(safety.reuse_verified_backup(selected))
            self.assertEqual(verified.call_count, 1)

    def test_reuse_cache_revalidates_after_backup_identity_change(self):
        selected = self.backup()
        self.assertTrue(safety.reuse_verified_backup(selected))
        replacement = self.root/'replacement.db.gz'
        shutil.copy2(selected, replacement)
        if selected.samefile(replacement):
            self.skipTest('temporary filesystem does not expose distinct file IDs')
        replacement.replace(selected)
        with patch.object(safety, '_verify_backup', wraps=safety._verify_backup) as verified:
            self.assertTrue(safety.reuse_verified_backup(selected))
        self.assertEqual(verified.call_count, 1)

    def test_reuse_cache_does_not_shortcut_explicit_verification_or_restore(self):
        selected = self.backup()
        self.assertTrue(safety.reuse_verified_backup(selected))
        with patch.object(safety, '_verify_backup', wraps=safety._verify_backup) as verified:
            self.assertTrue(safety.verify_backup(selected)['ok'])
            self.assertTrue(safety.verify_all(self.home)[0]['ok'])
            safety.restore(self.home, selected)
        self.assertEqual(verified.call_count, 3)

    def test_keeper_changed_while_checking_victim_stops_pruning(self):
        oldest = self.backup('victim')
        self.configure(False)
        keeper = self.backup('keeper')
        verify = safety.verify_backup
        def change_keeper(path):
            report = verify(path)
            if path == oldest:
                keeper.write_bytes(keeper.read_bytes()[:16])
            return report
        with patch.object(safety, 'verify_backup', side_effect=change_keeper), \
                self.assertRaisesRegex(ValueError, '轮换'):
            self.backup('current', keep=2)
        self.assertTrue(safety.verify(oldest)['ok'])
        self.assertFalse(safety.verify(keeper)['ok'])

    def test_nonempty_backup_wal_cannot_silently_restore_or_evict_a_legacy_image(self):
        self.configure(False)
        selected = self.backup()
        selected.with_suffix('.json').unlink()  # No checksum/counts to catch a dropped WAL row.
        core.store([dict(self.row, input=55)], self.ledger)
        with closing(sqlite3.connect(selected)) as writer:
            writer.execute('PRAGMA journal_mode=WAL')
            writer.execute('PRAGMA wal_autocheckpoint=0')
            with writer:
                core.store([dict(self.row, message_id='only-in-wal')], selected, connection=writer)
            self.assertEqual(writer.execute('SELECT COUNT(*) FROM usage').fetchone(), (2,))
            with closing(sqlite3.connect(selected.as_uri() + '?immutable=1', uri=True)) as stale:
                self.assertEqual(stale.execute('SELECT COUNT(*) FROM usage').fetchone(), (1,))
            self.assertIn('WAL', self.rejected(selected)['error'])
            with self.assertRaisesRegex(ValueError, 'WAL'):
                safety.drill(self.home, selected)
            self.backup(keep=1)
            self.assertTrue(selected.is_file())  # Pruning must not separate the main DB from the WAL.
        self.assertEqual(safety.verify(selected)['counts']['usage'], 2)  # Now clean and checkpointed.
        with closing(core.readonly(self.ledger)) as db:
            self.assertEqual(db.execute('SELECT input FROM usage').fetchone(), (55,))

    def test_backup_rollback_journal_and_symlinked_companions_fail_closed(self):
        self.configure(False)
        selected = self.backup()
        journal = Path(str(selected) + '-journal')
        journal.write_bytes(b'not detached')
        self.assertIn('回滚日志', self.rejected(selected)['error'])
        self.backup(keep=1)
        self.assertTrue(journal.is_file())
        journal.unlink()
        empty = self.root/'empty'
        empty.touch()
        for suffix in ('-wal', '-shm', '-journal'):
            link = Path(str(selected) + suffix)
            try:
                link.symlink_to(empty)
            except OSError as exc:
                self.skipTest(f'symlinks unavailable: {exc}')
            with self.subTest(companion=suffix):
                self.assertIn('普通文件', self.rejected(selected)['error'])
                self.backup(keep=1)
                self.assertTrue(link.is_symlink())
                self.assertTrue(selected.is_file())
            link.unlink()
        self.assertTrue(safety.verify(selected)['ok'])

    def test_restore_publish_failure_keeps_wal_and_selected_even_with_keep_one(self):
        selected = self.backup()
        self.configure(True, backup_keep=1)
        # Leave synthetic crash artifacts beside an unusable ledger; a failed
        # replacement must put each one back, not attach it to another database.
        self.ledger.write_bytes(b'corrupt current ledger')
        sidecars = [Path(str(self.ledger) + suffix) for suffix in ('-wal', '-shm', '-journal')]
        for p in sidecars:
            p.write_bytes(b'synthetic ' + p.name.encode())
        original = {p: p.read_bytes() for p in [selected, self.ledger, *sidecars]}
        replace = os.replace
        def fail_replace(src, dest):
            if Path(dest) == self.ledger:
                raise OSError(errno.ENOSPC, 'disk full')
            return replace(src, dest)
        with patch.object(safety.os, 'replace', side_effect=fail_replace), self.assertRaises(OSError):
            safety.restore(self.home, selected)
        self.assertEqual({p: p.read_bytes() for p in original}, original)
        self.assertFalse(list(self.home.glob('.ledger-restore-*')))
        # Normal current ledger: before-restore rotation must still protect the selection.
        for p in sidecars:
            p.unlink()
        self.ledger.unlink()
        core.store([dict(self.row, input=100)], self.ledger)
        with patch.object(safety.os, 'replace', side_effect=fail_replace), self.assertRaises(OSError):
            safety.restore(self.home, selected)
        self.assertTrue(safety.verify(selected)['ok'])
        self.assertEqual(len(safety.backups(self.home)), 2)
        with closing(core.readonly(self.ledger)) as db:
            self.assertEqual(db.execute('SELECT input FROM usage').fetchone(), (100,))

    def test_restore_and_drill_are_bound_to_original_verification_not_just_counts(self):
        first = self.backup('selected')
        core.store([dict(self.row, input=100)], self.ledger)
        other = self.backup('different')
        original = self.snapshot()
        copy = shutil.copyfile
        def swapped(src, dest):
            substitutes = {first: other, first.with_suffix('.json'): other.with_suffix('.json')}
            return copy(substitutes.get(src, src), dest)
        with patch.object(shutil, 'copyfile', side_effect=swapped), self.assertRaisesRegex(ValueError, '发生变化'):
            safety.drill(self.home, first)
        self.assertEqual(self.snapshot(), original)

        verified = safety._require_verified
        def swap_after_verifying(path, image):
            result = verified(path, image)
            copy(other, first)
            copy(other.with_suffix('.json'), first.with_suffix('.json'))
            return result
        with patch.object(safety, '_require_verified', side_effect=swap_after_verifying), \
                self.assertRaisesRegex(ValueError, '发生变化'):
            safety.restore(self.home, first)
        self.assertEqual(self.ledger.read_bytes(), original[self.ledger.relative_to(self.home)])


if __name__ == '__main__':
    unittest.main()
