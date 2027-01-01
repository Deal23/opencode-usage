"""Automated exchange and retry semantics for plain and gzip snapshots."""
from contextlib import closing, redirect_stdout
import gzip
import io
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from opencode_usage import automation, core, sync
from opencode_usage.workspace import inbox, state_path


def snapshot_serializations(serialized):
    """Count canonical snapshot payload serializations, not unrelated journal JSON."""
    return [call for call in serialized.call_args_list
            if isinstance(call.args[0], dict) and call.args[0].get('format') == 'ocusage-snapshot']


class SyncCompressionTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.exchange = self.root/'exchange'
        self.exchange.mkdir()
        self.plain = self.exchange/'a.snapshot.json'
        self.gz = self.exchange/'a.snapshot.json.gz'
        self.heartbeat = self.exchange/'a.status.json'
        self.home = self.root/'a'
        self.ledger = self.home/'ledger.db'
        self.config = {'device_name': 'Device A', 'exchange': str(self.exchange)}
        self.row = dict(zip(core.FIELDS, ('m', 's', 1000, 'p', 'model', 8, 2, 0, 0, 0, 0)))
        core.store([self.row], self.ledger, {'m': [{'id': 'a', 'name': 'Device A'}]})
        self.source = self.root/'empty-source.db'
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute('CREATE TABLE message(id TEXT, session_id TEXT, time_created INTEGER, data TEXT)')

    def publish(self, **config):
        return sync.publish(self.home, self.ledger, 'a', dict(self.config, **config))

    def refresh(self, device, **overrides):
        home = self.root/device
        config = dict(self.config, device_name=device.upper(), db=str(self.source))
        config.update(overrides)
        with patch.object(core, 'DEFAULT_LEDGER', home/'ledger.db'), \
                patch.object(Path, 'home', return_value=self.root/'user'), \
                patch('opencode_usage.safety.backup'), patch('opencode_usage.reference_costs.refresh'), \
                patch('opencode_usage.actions.show_report', return_value={}), redirect_stdout(io.StringIO()):
            return automation.refresh(config, device, home, open_report=False)

    def test_unchanged_publication_reads_once_and_reports_actual_file_bytes(self):
        for path, fmt in ((self.plain, 'json'), (self.gz, 'gzip')):
            with self.subTest(format=fmt):
                config = dict(compress_snapshots=fmt == 'gzip')
                result = self.publish(**config)
                self.assertEqual(result, {'format': fmt, 'bytes': path.stat().st_size})
                # Test both byte-for-byte reuse and a changed encoding of the same payload:
                # a receipt's old file size must not be returned after trailing whitespace.
                for trailer in (b'', gzip.compress(b'\n') if fmt == 'gzip' else b'\n'):
                    if trailer:
                        with path.open('ab') as stream:
                            stream.write(trailer)
                    original, mtime = path.read_bytes(), path.stat().st_mtime_ns
                    # Count at the transport boundary so a raw size probe or exporter's
                    # independent JSON/decompression pass would also be detected.
                    with patch.object(Path, 'open', autospec=True, side_effect=Path.open) as opened, \
                            patch.object(gzip, 'open', wraps=gzip.open) as gz_opened:
                        result = self.publish(**config)
                    paths = [c.args[0] for c in opened.call_args_list + gz_opened.call_args_list]
                    self.assertEqual(paths.count(path.resolve()), 1)
                    self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), (original, mtime))
                    self.assertEqual(result, {'format': fmt, 'bytes': len(original)})
                published = sync.load(self.home)['published']
                self.assertEqual({key: published[key] for key in result}, result)
                self.assertEqual(published['transport'], 'unknown')
                beat = json.loads(self.heartbeat.read_text(encoding='utf-8'))
                self.assertEqual(beat['format'], 'ocusage-status')
                self.assertNotIn('bytes', beat)

    def test_same_header_size_and_mtime_do_not_authorize_reuse(self):
        self.publish()
        before = self.plain.stat()
        raw = self.plain.read_bytes()
        edited = raw.replace(b'"input":8', b'"input":9')
        self.assertNotEqual(raw, edited)
        self.plain.write_bytes(edited)
        os.utime(self.plain, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(self.plain.stat().st_size, before.st_size)
        self.assertEqual(self.plain.stat().st_mtime_ns, before.st_mtime_ns)
        self.publish()
        data = core.read_snapshot(self.plain)
        self.assertEqual(data['records'][0]['input'], self.row['input'])
        self.assertEqual(data['content_hash'], core.content_hash(data))

    def test_slot_replaced_while_building_export_is_not_acknowledged(self):
        self.publish()
        state = state_path(self.home, 'sync-state.json')
        receipt, beat = state.read_bytes(), self.heartbeat.read_bytes()
        other = self.root/'other.json'
        core.export(self.ledger, 'foreign', other)
        foreign = other.read_bytes()
        build = core.export_data

        def swap_slot(*args, **kwargs):
            other.replace(self.plain)
            return build(*args, **kwargs)

        with patch.object(core, 'export_data', side_effect=swap_slot), self.assertRaisesRegex(ValueError, '发生变化'):
            self.publish()
        self.assertEqual(self.plain.read_bytes(), foreign)
        self.assertEqual(state.read_bytes(), receipt)
        self.assertEqual(self.heartbeat.read_bytes(), beat)

    def test_new_slot_rechecks_one_timestamp_change(self):
        read = sync.read_publication
        calls = []

        def touch_once(path, device):
            result = read(path, device)
            if not calls:
                stamp = path.stat()
                os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1_000_000_000))
            calls.append(result)
            return result

        with patch.object(sync, 'read_publication', side_effect=touch_once):
            self.publish()
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], calls[1])
        self.assertTrue(self.heartbeat.exists())

    def test_unstable_new_slot_does_not_advance_heartbeat(self):
        read = sync.read_publication

        def touch_each_time(path, device):
            result = read(path, device)
            stamp = path.stat()
            os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1_000_000_000))
            return result

        with patch.object(sync, 'read_publication', side_effect=touch_each_time) as verify, \
                self.assertRaisesRegex(ValueError, '两次回读期间文件时间戳'):
            self.publish()
        self.assertEqual(verify.call_count, 2)
        self.assertFalse(self.heartbeat.exists())
        self.assertFalse(sync.load(self.home).get('published'))

    def test_replaced_new_slot_is_not_retried(self):
        read = sync.read_publication

        def replace_after_read(path, device):
            result = read(path, device)
            copy = self.exchange/'replacement'
            copy.write_bytes(path.read_bytes())
            copy.replace(path)
            return result

        with patch.object(sync, 'read_publication', side_effect=replace_after_read) as verify, \
                self.assertRaisesRegex(ValueError, '被替换'):
            self.publish()
        self.assertEqual(verify.call_count, 1)
        self.assertFalse(self.heartbeat.exists())

    def test_toggle_receipt_heartbeat_and_stable_bytes(self):
        self.publish(compress_exports=True)  # Independent local-export setting.
        original = core.read_snapshot(self.plain)
        self.assertFalse(self.gz.exists())
        self.assertEqual(self.refresh('b')['imported']['added'], 1)

        self.publish(compress_snapshots=True)
        self.assertFalse(self.plain.exists())
        self.assertEqual(self.gz.read_bytes()[:2], b'\x1f\x8b')
        data = core.read_snapshot(self.gz)
        beat = json.loads(self.heartbeat.read_text(encoding='utf-8'))
        self.assertEqual(data['content_hash'], original['content_hash'])
        self.assertEqual(beat['content_hash'], core.content_hash(data))
        saved, mtime = self.gz.read_bytes(), self.gz.stat().st_mtime_ns
        result = self.refresh('a', compress_snapshots=True, device_name=self.config['device_name'])
        self.assertTrue(result['ok'], result['errors'])
        self.assertNotIn('a', sync.load(self.home)['devices'])  # No receipt for our own gzip file.
        self.assertEqual((self.gz.read_bytes(), self.gz.stat().st_mtime_ns), (saved, mtime))

        result = self.refresh('b')
        self.assertTrue(result['ok'], result['errors'])
        self.assertEqual((result['imported']['added'], result['imported']['skipped']), (0, 1))
        entry = sync.load(self.root/'b')['devices']['a']
        self.assertEqual(entry['recent_hashes'], [data['content_hash']])
        self.assertEqual(entry['exported_at'], data['exported_at'])
        self.assertEqual(entry['checked_at'], json.loads(self.heartbeat.read_text())['checked_at'])
        self.assertNotIn('b', sync.load(self.root/'b')['devices'])

        self.publish(compress_snapshots=False)
        self.assertFalse(self.gz.exists())
        self.assertEqual(core.read_snapshot(self.plain)['content_hash'], data['content_hash'])
        self.assertEqual(json.loads(self.heartbeat.read_text())['content_hash'], data['content_hash'])

    def test_first_switch_retires_verified_pre_compression_publication(self):
        # A 0.2.6 normal automatic publication with the original receipt/heartbeat schemas.
        core.export(self.ledger, 'a', self.plain, self.config['device_name'], local_only=True)
        old = core.read_snapshot(self.plain)
        previous = dict(device='a', checked_at=old['exported_at'], exported_at=old['exported_at'],
                        content_hash=old['content_hash'], records=1, transport='unknown')
        core.atomic_json(state_path(self.home, 'sync-state.json'), {'devices': {}, 'published': previous})
        core.atomic_json(self.heartbeat, dict(format='ocusage-status', version=1, device='a',
                         checked_at=previous['checked_at'], content_hash=previous['content_hash']))
        core.store([dict(self.row, input=20)], self.ledger)
        self.publish(compress_snapshots=True)
        self.assertFalse(self.plain.exists())
        self.assertNotEqual(core.read_snapshot(self.gz)['content_hash'], old['content_hash'])
        self.publish()
        self.assertFalse(self.gz.exists())
        self.assertEqual(core.read_snapshot(self.plain)['records'][0]['input'], 20)

    def test_single_file_does_not_require_matching_heartbeat_or_publish_state(self):
        self.publish(compress_snapshots=True)
        beat = json.loads(self.heartbeat.read_text())
        core.atomic_json(self.heartbeat, dict(beat, content_hash='old hash'))
        result = self.refresh('b')
        self.assertTrue(result['ok'], result['errors'])
        self.assertEqual(result['records'], 1)
        self.assertNotIn('checked_at', sync.load(self.root/'b')['devices']['a'])
        self.heartbeat.unlink()
        state_path(self.home, 'sync-state.json').unlink()
        core.store([dict(self.row, input=30)], self.ledger)
        self.publish(compress_snapshots=True)
        self.assertEqual(core.read_snapshot(self.gz)['records'][0]['input'], 30)
        self.heartbeat.unlink()
        result = self.refresh('b')
        self.assertEqual(result['imported']['updated'], 1)

    def test_receiver_rejects_damaged_single_slot_until_publisher_repairs_it(self):
        for name, receiver in ((self.plain.name, 'b'), (self.gz.name, 'c')):
            with self.subTest(path=name):
                path = self.exchange/receiver/name
                compressed = path.suffix == '.gz'
                config = dict(exchange=str(path.parent), compress_snapshots=compressed)
                self.publish(**config)
                (path.parent/self.heartbeat.name).unlink()
                data = core.read_snapshot(path)
                data['records'][0]['input'] += 100  # A valid row, but not the published payload.
                core.atomic_json(path, data, compress=compressed)
                damaged = path.read_bytes()

                home = self.root/receiver
                result = self.refresh(receiver, **config)
                self.assertFalse(result['ok'])
                self.assertEqual((result['imported']['failed'], result['records']), (1, 0))
                self.assertNotIn('a', sync.load(home)['devices'])
                self.assertEqual(path.read_bytes(), damaged)

                self.publish(**config)
                result = self.refresh(receiver, **config)
                self.assertTrue(result['ok'], result['errors'])
                self.assertEqual((result['imported']['added'], result['records']), (1, 1))
                self.assertEqual(sync.load(home)['devices']['a']['recent_hashes'], [data['content_hash']])
                with closing(core.readonly(home/'ledger.db')) as db:
                    self.assertEqual(db.execute('SELECT input FROM usage').fetchone(), (self.row['input'],))

    def test_legacy_and_renamed_exchange_sources_allow_omitted_but_not_invalid_hashes(self):
        data = dict(format='ocusage-snapshot', version=2, device='remote', records=[self.row])
        core.atomic_json(self.plain, dict(data, version=1, device='a'))
        core.atomic_json(self.exchange/'renamed.snapshot.json', data)
        core.atomic_json(self.exchange/'damaged.snapshot.json', dict(data, device='bad', content_hash=None))
        result = self.refresh('b')
        self.assertEqual((result['records'], result['imported']['failed']), (1, 1))
        self.assertEqual(set(sync.load(self.root/'b')['devices']), {'a', 'remote'})

    def test_gzip_receive_retry_queues_and_corrupt_exchange_source(self):
        self.publish(compress_snapshots=True)
        (self.root/'b'/'imports').mkdir(parents=True)
        retry = inbox(self.root/'b')/'retry.snapshot.json.gz'
        retry.parent.mkdir(parents=True)
        pending = self.root/'b'/'imports'/'pending.snapshot.json.gz'
        pending.write_bytes(self.gz.read_bytes())
        retry.write_bytes(self.gz.read_bytes())
        bad = self.exchange/'corrupt.snapshot.json.gz'
        damaged = self.gz.read_bytes()[:-5]
        bad.write_bytes(damaged)
        result = self.refresh('b')
        self.assertFalse(result['ok'])
        imported = result['imported']
        self.assertEqual((imported['added'], imported['skipped'], imported['failed']), (1, 2, 1))
        self.assertTrue(any(bad.name in error for error in result['errors']))
        self.assertFalse(pending.exists())
        self.assertFalse(retry.exists())
        self.assertEqual(bad.read_bytes(), damaged)
        self.assertTrue(self.gz.exists())
        self.assertEqual(set(sync.load(self.root/'b')['devices']), {'a'})
        self.assertEqual(core.read_snapshot(self.exchange/'b.snapshot.json')['records'], [])

    def test_failed_merge_keeps_gzip_retry_until_acknowledged(self):
        self.publish(compress_snapshots=True)
        original = self.gz.read_bytes()
        data = core.read_snapshot(self.gz)
        home = self.root/'z'  # The exchange source sorts before its retry item.
        ledger = home/'ledger.db'
        core.store([dict(self.row, model='conflict')], ledger)
        with self.assertRaisesRegex(ValueError, '不兼容'):
            sync.accept(home, self.gz, data, ledger)
        retry, = inbox(home).iterdir()
        self.assertEqual(retry.name, f"{core.content_hash(data)}.snapshot.json.gz")
        self.assertEqual(retry.read_bytes()[:2], b'\x1f\x8b')
        self.assertEqual(core.read_snapshot(retry), data)
        self.assertEqual(self.gz.read_bytes(), original)
        self.assertNotIn('a', sync.load(home)['devices'])

        # Correct the fixture's conflicting ledger, then let refresh replay both inputs.
        with closing(core.connect(ledger)) as db, db:
            db.execute('DELETE FROM usage')
        result = self.refresh('z')
        self.assertTrue(result['ok'], result['errors'])
        self.assertEqual(result['imported']['added'], 1)
        self.assertFalse(retry.exists())
        self.assertEqual(self.gz.read_bytes(), original)
        self.assertEqual(sync.load(home)['devices']['a']['content_hash'], data['content_hash'])

    def test_failed_replacement_validation_keeps_prior_publication(self):
        self.publish()
        saved, beat = self.plain.read_bytes(), self.heartbeat.read_bytes()
        receipt = state_path(self.home, 'sync-state.json').read_bytes()
        read = core.read_snapshot

        def wrong_device(path):
            data = read(path)
            return dict(data, device='foreign') if path.name == self.gz.name else data

        with patch.object(core, 'read_snapshot', side_effect=wrong_device), self.assertRaises(ValueError):
            self.publish(compress_snapshots=True)
        self.assertEqual(self.plain.read_bytes(), saved)
        self.assertEqual(self.heartbeat.read_bytes(), beat)
        self.assertEqual(state_path(self.home, 'sync-state.json').read_bytes(), receipt)

    def test_wrong_replacement_cannot_advance_receipt_or_heartbeat_or_prune(self):
        self.publish()
        stale = core.read_snapshot(self.plain)
        prior_file, prior_beat = self.plain.read_bytes(), self.heartbeat.read_bytes()
        state = state_path(self.home, 'sync-state.json')
        prior_receipt = state.read_bytes()
        core.store([dict(self.row, input=15)], self.ledger)
        write = core.atomic_json
        for path, reads in ((self.plain, 2), (self.gz, 1)):
            with self.subTest(path=path.name):
                def write_stale(dest, data, **kwargs):
                    # A valid same-device file, with a self-consistent but *unintended* digest.
                    return write(dest, stale if dest == path.resolve() else data, **kwargs)

                with patch.object(core, 'atomic_json', side_effect=write_stale), \
                        patch.object(core, '_load_snapshot_json', wraps=core._load_snapshot_json) as read, \
                        self.assertRaisesRegex(ValueError, '验证失败'):
                    self.publish(compress_snapshots=path == self.gz)
                self.assertEqual([c.args[0] for c in read.call_args_list], [path.resolve()] * reads)
                self.assertEqual(self.plain.read_bytes(), prior_file)
                self.assertEqual(self.heartbeat.read_bytes(), prior_beat)
                self.assertEqual(state.read_bytes(), prior_receipt)

    def test_corrupt_or_oversize_existing_gzip_is_not_replaced(self):
        self.publish(compress_snapshots=True)
        saved = self.gz.read_bytes()
        state = state_path(self.home, 'sync-state.json')
        receipt, beat = state.read_bytes(), self.heartbeat.read_bytes()
        for kind, raw in (('truncated', saved[:-1]), ('oversize', saved + gzip.compress(b' ' * (1024 * 1024)))):
            with self.subTest(kind=kind), patch.dict(os.environ, OCU_MAX_GZIP_MIB='1'):
                self.gz.write_bytes(raw)
                with self.assertRaises(ValueError):
                    self.publish(compress_snapshots=True)
                self.assertEqual(self.gz.read_bytes(), raw)
                self.assertEqual(state.read_bytes(), receipt)
                self.assertEqual(self.heartbeat.read_bytes(), beat)

    def test_never_prune_or_overwrite_unowned_legacy_or_changed_file(self):
        legacy = dict(format='ocusage-snapshot', version=1, device='a', records=[self.row])
        core.atomic_json(self.plain, legacy)
        saved = self.plain.read_bytes()
        self.publish(compress_snapshots=True)
        self.assertEqual(self.plain.read_bytes(), saved)
        with self.assertRaises(ValueError):
            self.publish()
        self.assertEqual(self.plain.read_bytes(), saved)
        self.assertTrue(self.gz.is_file())

        # Even a canonical file once published here is not ours if replaced.
        self.plain.unlink()
        core.atomic_json(self.gz, dict(legacy, version=2), compress=True)
        changed = self.gz.read_bytes()
        self.publish()
        self.assertEqual(self.gz.read_bytes(), changed)

    def test_previous_receipt_cannot_authorize_an_edited_or_foreign_source(self):
        self.publish()
        edited = core.read_snapshot(self.plain)
        edited['records'][0]['input'] += 1  # Device, declared hash and timestamp still match the receipt.
        core.atomic_json(self.plain, edited)
        saved = self.plain.read_bytes()
        self.publish(compress_snapshots=True)
        self.assertEqual(self.plain.read_bytes(), saved)
        with self.assertRaises(ValueError):
            self.publish()
        self.assertEqual(self.plain.read_bytes(), saved)

        core.export(self.ledger, 'foreign', self.plain)
        foreign = self.plain.read_bytes()
        with self.assertRaises(ValueError):
            self.publish()
        self.assertEqual(self.plain.read_bytes(), foreign)
        self.assertTrue(self.gz.exists())

    def test_symlink_never_pruned_or_used_as_destination(self):
        self.publish()
        source = self.root/'personal.snapshot.json'
        self.plain.rename(source)
        try:
            self.plain.symlink_to(source)
        except OSError as exc:
            self.skipTest(f'symlinks unavailable: {exc}')
        saved = source.read_bytes()
        self.publish(compress_snapshots=True)
        self.assertTrue(self.plain.is_symlink())
        with self.assertRaises(ValueError):
            self.publish()
        self.assertEqual(source.read_bytes(), saved)
        self.assertTrue(self.plain.is_symlink())

    def test_both_present_use_committed_hash_not_suffix_timestamp_or_mtime(self):
        self.publish()
        stale = core.read_snapshot(self.plain)
        stale['exported_at'] = '2099-01-01T00:00:00+00:00'
        # Deliberately change the digest; a partial/renamed publication could
        # contain data no longer allowed by the sender's current privacy scope.
        stale['records'].append(dict(self.row, message_id='private'))
        stale['content_hash'] = core.content_hash(stale)
        self.gz.write_bytes(gzip.compress(json.dumps(stale).encode()))
        result = self.refresh('b')
        self.assertTrue(result['ok'], result['errors'])
        self.assertEqual((result['records'], result['imported']['skipped']), (1, 1))
        self.assertEqual(sync.load(self.root/'b')['devices']['a']['content_hash'], core.read_snapshot(self.plain)['content_hash'])
        self.assertEqual(core.read_snapshot(self.gz), stale)

        # Absent an authoritative marker, don't silently select either version.
        self.heartbeat.unlink()
        result = self.refresh('c')
        self.assertFalse(result['ok'])
        self.assertEqual(result['records'], 0)
        self.assertNotIn('a', sync.load(self.root/'c')['devices'])

    def test_unconfirmed_slot_cannot_use_an_invalid_alternate_for_confirmation(self):
        self.publish()
        data = core.read_snapshot(self.plain)
        core.atomic_json(self.gz, dict(data, content_hash='wrong'), compress=True)
        self.assertTrue(sync.current_exchange_snapshot(self.plain, data))  # Confirmed by the heartbeat.
        self.heartbeat.unlink()
        with self.assertRaisesRegex(ValueError, '哈希无效'):
            sync.current_exchange_snapshot(self.plain, data)

    def test_refresh_hashes_snapshot_once_across_selection_archive_and_receipt(self):
        core.export(self.ledger, 'remote', self.plain)
        expected = core.read_snapshot(self.plain)['content_hash']
        with patch.object(core, 'content_hash', wraps=core.content_hash) as hashed, \
                patch.object(core.json, 'dumps', wraps=core.json.dumps) as serialized, \
                patch('opencode_usage.maintenance.refresh_backup'), \
                patch('opencode_usage.maintenance.refresh_report', return_value=(True, False)), \
                patch.object(core, 'collect', return_value=0), \
                patch.object(sync, 'publish', return_value={'format': 'json', 'bytes': 0}):
            result = self.refresh('b')
        self.assertTrue(result['ok'], result['errors'])
        self.assertEqual(result['imported']['added'], 1)
        self.assertEqual(hashed.call_count, 1)
        self.assertEqual(len(snapshot_serializations(serialized)), 1)
        entry = sync.load(self.root/'b')['devices']['remote']
        self.assertEqual(entry['content_hash'], expected)
        self.assertEqual(entry['recent_hashes'], [expected])

    def test_competing_slots_hash_each_read_snapshot_once(self):
        plain = self.exchange/'remote.snapshot.json'
        compressed = self.exchange/'remote.snapshot.json.gz'
        core.export(self.ledger, 'remote', plain)
        core.atomic_json(compressed, core.read_snapshot(plain), compress=True)
        with patch.object(core, 'read_snapshot', wraps=core.read_snapshot) as read, \
                patch.object(core, 'content_hash', wraps=core.content_hash) as hashed, \
                patch.object(core.json, 'dumps', wraps=core.json.dumps) as serialized, \
                patch('opencode_usage.maintenance.refresh_backup'), \
                patch('opencode_usage.maintenance.refresh_report', return_value=(True, False)), \
                patch.object(core, 'collect', return_value=0), \
                patch.object(sync, 'publish', return_value={'format': 'json', 'bytes': 0}):
            result = self.refresh('b')
        self.assertTrue(result['ok'], result['errors'])
        self.assertEqual((result['imported']['added'], result['imported']['skipped']), (1, 1))
        # Each main/alternate read is hashed once; no downstream stage hashes it again.
        self.assertEqual((read.call_count, hashed.call_count, len(snapshot_serializations(serialized))), (4, 4, 4))

    def test_refresh_reuses_digest_without_accepting_an_invalid_declaration(self):
        core.export(self.ledger, 'remote', self.plain)
        data = core.read_snapshot(self.plain)
        data['content_hash'] = 'wrong'
        core.atomic_json(self.plain, data)
        original = self.plain.read_bytes()
        with patch.object(core, 'content_hash', wraps=core.content_hash) as hashed, \
                patch.object(core.json, 'dumps', wraps=core.json.dumps) as serialized, \
                patch('opencode_usage.maintenance.refresh_backup'), \
                patch('opencode_usage.maintenance.refresh_report', return_value=(True, False)), \
                patch.object(core, 'collect', return_value=0), \
                patch.object(sync, 'publish', return_value={'format': 'json', 'bytes': 0}):
            result = self.refresh('b')
        self.assertFalse(result['ok'])
        self.assertEqual((result['imported']['failed'], result['records']), (1, 0))
        self.assertTrue(any('哈希无效' in error for error in result['errors']))
        self.assertEqual((hashed.call_count, len(snapshot_serializations(serialized))), (1, 1))
        self.assertNotIn('remote', sync.load(self.root/'b')['devices'])
        self.assertEqual(self.plain.read_bytes(), original)

    def test_no_marker_identical_transports_still_deduplicate(self):
        core.export(self.ledger, 'remote', self.exchange/'remote.snapshot.json')
        core.export(self.ledger, 'remote', self.exchange/'remote.snapshot.json.gz')
        result = self.refresh('b')
        self.assertTrue(result['ok'], result['errors'])
        self.assertEqual((result['imported']['added'], result['imported']['skipped']), (1, 1))


if __name__ == '__main__':
    unittest.main()
