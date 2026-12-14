from datetime import datetime
import gzip
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from opencode_usage import core, sync


class SnapshotGzipTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ledger = self.root / 'ledger.db'
        self.gz = self.root / 'example.snapshot.json.gz'
        self.row = dict(zip(core.FIELDS, ('m', 's', 1700000000000, 'p', '模型', 9, 4, 1, 2, 0, 0.25)))
        core.store([self.row], self.ledger, {'m': [{'id': 'test', 'name': '测试'}]})

    @patch.dict(os.environ, PATH='')
    @patch('subprocess.Popen', side_effect=AssertionError('snapshot transport must not require external programs'))
    def test_plain_and_gzip_roundtrip_with_same_logical_hash(self, _no_subprocess):
        plain = self.root / 'example.snapshot.json'
        for path in (plain, self.gz):
            self.assertEqual(core.export(self.ledger, 'test', path), 1)
        compressed = json.loads(gzip.decompress(self.gz.read_bytes()).decode('utf-8'))
        self.assertEqual(core.read_snapshot(self.gz), compressed)
        uncompressed = json.loads(plain.read_text(encoding='utf-8'))
        self.assertEqual(core.read_snapshot(plain), uncompressed)
        self.assertEqual(compressed['content_hash'], core.content_hash(uncompressed))
        compressed.pop('exported_at')
        uncompressed.pop('exported_at')
        self.assertEqual(compressed, uncompressed)
        self.assertEqual(compressed['records'], [self.row])
        imported = self.root / 'imported.db'
        self.assertEqual(sync.import_snapshot(self.gz, imported), 1)
        self.assertEqual(sync.import_snapshot(plain, imported), 0)

    def test_unchanged_gzip_is_not_replaced(self):
        core.export(self.ledger, 'test', self.gz)
        before = self.gz.read_bytes()
        os.utime(self.gz, (1000000000, 1000000000))
        mtime = self.gz.stat().st_mtime_ns
        self.assertEqual(core.export(self.ledger, 'test', self.gz), 1)
        self.assertEqual(self.gz.read_bytes(), before)
        self.assertEqual(self.gz.stat().st_mtime_ns, mtime)
        core.store([dict(self.row, input=12)], self.ledger)
        core.export(self.ledger, 'test', self.gz)
        self.assertEqual(core.read_snapshot(self.gz)['records'][0]['input'], 12)

    def test_reexport_repairs_incomplete_or_stale_publication(self):
        for path in (self.root / 'plain.snapshot.json', self.gz):
            core.export(self.ledger, 'test', path)
            expected = core.read_snapshot(path)
            for field, value in (('content_hash', None), ('content_hash', 'wrong'),
                                 ('exported_at', None), ('exported_at', 'not a date'),
                                 ('exported_at', '2026-01-01T00:00:00'),
                                 ('device_name', 'changed despite matching declared hash')):
                with self.subTest(path=path.name, field=field, value=value):
                    stale = expected.copy()
                    if value is None:
                        del stale[field]
                    else:
                        stale[field] = value
                    raw = json.dumps(stale).encode('utf-8')
                    path.write_bytes(gzip.compress(raw) if path == self.gz else raw)
                    self.assertEqual(core.read_snapshot(path), stale)  # Legacy imports still work.
                    core.export(self.ledger, 'test', path)
                    repaired = core.read_snapshot(path)
                    self.assertEqual(repaired['content_hash'], expected['content_hash'])
                    self.assertEqual(core.content_hash(repaired), expected['content_hash'])
                    self.assertIsNotNone(datetime.fromisoformat(repaired['exported_at']).tzinfo)

    def test_bad_gzip_rejected_before_import(self):
        core.export(self.ledger, 'test', self.gz)
        valid = self.gz.read_bytes()
        imported = self.root / 'imported.db'
        for kind, raw in (
            ('not gzip', b'not gzip'),
            ('truncated trailer', valid[:-1]),
            ('bad CRC', valid[:-8] + bytes([valid[-8] ^ 1]) + valid[-7:]),
            ('invalid deflate block', gzip.compress(b'{}', mtime=0)[:10] + b'\x07'),
            ('invalid JSON', gzip.compress(b'{')),
            ('not a snapshot', gzip.compress(b'{}')),
        ):
            with self.subTest(kind=kind):
                self.gz.write_bytes(raw)
                with self.assertRaises((ValueError, OSError)):
                    sync.import_snapshot(self.gz, imported)
                self.assertFalse(imported.exists())
        self.gz.write_bytes(valid[:-1])
        core.export(self.ledger, 'test', self.gz)
        self.assertEqual(core.read_snapshot(self.gz)['records'], [self.row])

    def test_gzip_limit_counts_utf8_bytes_on_read_and_write(self):
        limit = 1024 * 1024
        data = dict(format='ocusage-snapshot', version=2, device='test', records=[], device_name='')
        room = limit - len(json.dumps(data, separators=(',', ':')).encode('utf-8'))
        data['device_name'] = '测' * (room // 3) + 'x' * (room % 3)
        with patch.dict(os.environ, OCU_MAX_GZIP_MIB='1'):
            core.atomic_json(self.gz, data, compress=True)
            original = self.gz.read_bytes()
            self.assertEqual(len(gzip.decompress(original)), limit)
            self.assertEqual(core.read_snapshot(self.gz), data)

            # The label fits in 1 MiB in characters, but the exported UTF-8 bytes do not.
            with self.assertRaisesRegex(ValueError, r'1 MiB.*OCU_MAX_GZIP_MIB.*\.json'):
                core.export(self.ledger, 'test', self.gz, device_name=data['device_name'])
            self.assertEqual(self.gz.read_bytes(), original)
            self.assertEqual(set(self.root.iterdir()), {self.gz, self.ledger})

            # A second gzip member containing valid JSON whitespace is still over budget.
            oversized = original + gzip.compress(b' ')
            self.gz.write_bytes(oversized)
            with self.assertRaisesRegex(ValueError, 'OCU_MAX_GZIP_MIB'):
                core.read_snapshot(self.gz)
            with self.assertRaisesRegex(ValueError, 'OCU_MAX_GZIP_MIB'):
                core.export(self.ledger, 'test', self.gz)
            self.assertEqual(self.gz.read_bytes(), oversized)
            plain = self.root / 'large.snapshot.json'
            core.export(self.ledger, 'test', plain, device_name=data['device_name'])
            self.assertEqual(core.read_snapshot(plain)['device_name'], data['device_name'])
        with patch.dict(os.environ, OCU_MAX_GZIP_MIB='2'):
            self.assertEqual(core.read_snapshot(self.gz), data)

    def test_invalid_gzip_limit_affects_only_gzip(self):
        with patch.dict(os.environ, OCU_MAX_GZIP_MIB='1'):
            core.export(self.ledger, 'test', self.gz)
        original = self.gz.read_bytes()
        for value in ('', '-1', '0', '1.5', 'oops'):
            with self.subTest(value=value), patch.dict(os.environ, OCU_MAX_GZIP_MIB=value):
                with self.assertRaisesRegex(ValueError, 'OCU_MAX_GZIP_MIB'):
                    core.read_snapshot(self.gz)
                with self.assertRaisesRegex(ValueError, 'OCU_MAX_GZIP_MIB'):
                    core.export(self.ledger, 'test', self.gz)
                new = self.root / 'new.snapshot.json.gz'
                with self.assertRaisesRegex(ValueError, 'OCU_MAX_GZIP_MIB'):
                    core.export(self.ledger, 'test', new)
                self.assertFalse(new.exists())
                self.assertEqual(self.gz.read_bytes(), original)
                plain = self.root / 'plain.snapshot.json'
                core.export(self.ledger, 'test', plain)
                self.assertEqual(core.read_snapshot(plain)['records'], [self.row])

    def test_failed_gzip_write_preserves_destination(self):
        core.export(self.ledger, 'test', self.gz)
        original = self.gz.read_bytes()
        with patch('opencode_usage.files.os.fsync', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                core.export(self.ledger, 'another-device', self.gz)
        self.assertEqual(self.gz.read_bytes(), original)
        self.assertEqual(set(self.root.iterdir()), {self.ledger, self.gz})

    def test_cli_export_and_report(self):
        report = self.root / 'report.html'
        with patch.object(core, 'DEFAULT_LEDGER', self.ledger), patch.object(Path, 'home', return_value=self.root), \
                patch('sys.stdout', new_callable=io.StringIO), patch('sys.stderr', new_callable=io.StringIO):
            for command in (['export', '--device', 'test', '--output', str(self.gz)],
                            ['report', str(self.gz), '--output', str(report)]):
                with patch('sys.argv', ['ocusage', *command]):
                    core.main()
        self.assertEqual(core.read_snapshot(self.gz)['records'], [self.row])
        self.assertTrue(report.is_file())


if __name__ == '__main__':
    unittest.main()
