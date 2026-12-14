import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from opencode_usage import actions, core, menu


class SnapshotExportTests(unittest.TestCase):
    def test_paths_privacy_and_existing_file(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp)
            ledger = home/'ledger.db'
            with closing(core.connect(ledger)):
                pass
            with patch.object(core, 'DEFAULT_LEDGER', ledger):
                default = actions.export_snapshot(home, 'device', 'local')
                self.assertEqual(default.parent, (home/'manual-exports').resolve())
                self.assertEqual(core.read_snapshot(default)['device'], 'device')
                custom = home/'custom.snapshot.json'
                actions.export_snapshot(home, 'device', 'local', str(custom), False)
                self.assertEqual(core.read_snapshot(custom)['sessions'], [])
                contents = custom.read_bytes()
                with self.assertRaises(ValueError):
                    actions.export_snapshot(home, 'device', 'local', str(custom))
                self.assertEqual(custom.read_bytes(), contents)
                directory = home/'chosen'
                directory.mkdir()
                self.assertEqual(actions.export_snapshot(home, 'device', 'local', str(directory)).parent, directory.resolve())

    def test_compressed_export_preference_and_filename_override(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp)
            ledger = home/'ledger.db'
            config = {'device_name': 'local', 'compress_exports': True}
            row = dict(zip(core.FIELDS, ('m', 's', 1700000000000, 'p', 'model', 10, 2, 0, 0, 0, 0)))
            core.store([row], ledger, {'m': [{'id': 'device', 'name': 'local'}]})
            with closing(core.connect(ledger)) as db, db:
                core.metadata_schema(db)
                db.execute('INSERT INTO session_meta(session_id,title,project,time_updated) VALUES (?,?,?,?)',
                           ('s', '测试标题', '/sample/project', row['created_ms']))
            with patch.object(core, 'DEFAULT_LEDGER', ledger):
                auto = menu.manual_export(home, 'device', config, '', False)
                self.assertTrue(auto.name.endswith('.snapshot.json.gz'))
                self.assertEqual(auto.read_bytes()[:2], b'\x1f\x8b')
                summary = actions.export_summary(auto, False)
                self.assertIn('仅用量快照', summary)
                self.assertIn(f'gzip · {auto.stat().st_size:,} 字节', summary)
                plain = menu.manual_export(home, 'device', config, str(home/'plain.json'), False)
                self.assertEqual(plain.read_bytes()[:1], b'{')
                self.assertEqual(core.read_snapshot(plain)['content_hash'], core.read_snapshot(auto)['content_hash'])
                config['compress_exports'] = False
                explicit = menu.manual_export(home, 'device', config, str(home/'manual.snapshot.json.gz'), True)
                full, usage = core.read_snapshot(explicit), core.read_snapshot(auto)
                self.assertEqual(usage['sessions'], [])
                self.assertEqual(full['sessions'], [dict(session_id='s', title='测试标题', project='/sample/project', time_updated=row['created_ms'])])
                self.assertEqual(full['records'], usage['records'])
                self.assertEqual(full['sources'], usage['sources'])
                with self.assertRaises(ValueError):
                    menu.manual_export(home, 'device', config, str(explicit), True)

    def test_refresh_prunes_only_verified_exports_across_formats(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp)
            ledger = home/'ledger.db'
            folder = home/'exports'
            config = {'device_name': 'local', 'compress_exports': True}
            with closing(core.connect(ledger)):
                pass
            old = folder/'usage-local-20260101-120000.snapshot.json'
            core.export(ledger, 'local', old)
            unknown = folder/'keep.snapshot.json.gz'
            damaged = folder/'usage-local-20260101-120001.snapshot.json.gz'
            unknown.write_bytes(b'user file')
            damaged.write_bytes(b'not gzip')
            with patch.object(core, 'DEFAULT_LEDGER', ledger), patch.object(menu, 'notice'), patch.object(actions, 'notice'), \
                 patch('opencode_usage.automation.refresh', side_effect=lambda *a, **kw: dict(ok=True, errors=[])):
                result = menu.refresh(config, 'local', home)
                compressed = Path(result['export'])
                self.assertEqual(result['export_info'], {'format': 'gzip', 'bytes': compressed.stat().st_size})
                self.assertTrue(compressed.name.endswith('.snapshot.json.gz'))
                self.assertEqual(core.read_snapshot(compressed)['device'], 'local')
                self.assertFalse(old.exists())
                config['compress_exports'] = False
                plain = Path(menu.refresh(config, 'local', home)['export'])
            self.assertEqual(plain.suffix, '.json')
            self.assertFalse(compressed.exists())
            self.assertEqual(unknown.read_bytes(), b'user file')
            self.assertEqual(damaged.read_bytes(), b'not gzip')

    def test_refresh_refuses_full_export_to_exchange_from_old_config(self):
        with TemporaryDirectory() as tmp:
            home, exchange = Path(tmp)/'home', Path(tmp)/'exchange'
            exchange.mkdir()
            ledger = home/'ledger.db'
            row = dict(zip(core.FIELDS, ('m', 's', 1000, 'p', 'm', 1, 0, 0, 0, 0, 0)))
            core.store([row], ledger, {'m': [{'id': 'local', 'name': 'local'}]})
            with closing(core.connect(ledger)) as db, db:
                core.metadata_schema(db)
                db.execute("INSERT INTO session_meta(session_id,title,project) VALUES ('s','private','/private')")
            config = dict(device_name='local', db=str(home/'offline.db'), exchange=str(exchange), export_dir=str(exchange))
            with patch.object(core, 'DEFAULT_LEDGER', ledger), patch.object(Path, 'home', return_value=home), \
                 patch.object(menu, 'notice'), patch.object(actions, 'notice'):
                result = menu.refresh(config, 'local', home, interactive=False)
            self.assertTrue(any('默认导出目录' in err for err in result['errors']))
            self.assertEqual({p.name for p in exchange.iterdir()}, {'local.snapshot.json', 'local.status.json'})
            self.assertEqual(core.read_snapshot(exchange/'local.snapshot.json')['sessions'], [])

    def test_retry_queue_keeps_both_snapshot_formats(self):
        from opencode_usage.workspace import inbox, organize_inbox, snapshot_files
        with TemporaryDirectory() as tmp:
            home = Path(tmp)
            legacy = home/'imports'
            legacy.mkdir()
            names = ['a.snapshot.json', 'a.snapshot.json.gz']
            for name in names:
                (legacy/name).write_bytes(name.encode())
            (legacy/'notes.gz').write_bytes(b'keep')
            organize_inbox(home)
            self.assertEqual({p.name: p.read_bytes() for p in snapshot_files(inbox(home))},
                             {name: name.encode() for name in names})
            self.assertEqual(list(legacy.iterdir()), [legacy/'notes.gz'])

    def test_string_compression_flags_are_not_implicitly_enabled(self):
        from opencode_usage.interaction import configuration
        with TemporaryDirectory() as tmp:
            home = Path(tmp)
            for key in ('compress_snapshots', 'compress_exports'):
                with self.subTest(key=key):
                    core.atomic_json(home/'menu-config.json', {key: 'false'})
                    with self.assertRaisesRegex(ValueError, key):
                        configuration(home)

    def test_terminal_preferences_are_independent_and_exchange_is_opt_in(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp)
            config = {'device_name': 'local'}
            with patch.object(menu, 'notice'), patch.object(menu, 'prompt', side_effect=['3', '0']):
                menu.preferences(home, config)
            self.assertTrue(config['compress_exports'])
            with patch.object(menu, 'notice'), patch.object(menu, 'prompt', side_effect=['7', 'n', '0']):
                menu.sync_preferences(home, config)
            self.assertFalse(config.get('compress_snapshots', False))
            with patch.object(menu, 'notice'), patch.object(menu, 'prompt', side_effect=['7', 'y', '0']):
                menu.sync_preferences(home, config)
            self.assertTrue(config['compress_snapshots'])
            self.assertTrue(config['compress_exports'])

    def test_configured_default_and_missing_directory(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp)
            ledger = home/'ledger.db'
            with closing(core.connect(ledger)):
                pass
            folder = home/'custom'
            folder.mkdir()
            config = {'device_name': 'local', 'export_dir': str(folder)}
            with patch.object(core, 'DEFAULT_LEDGER', ledger):
                result = menu.manual_export(home, 'device', config, '', False)
                self.assertEqual(result.parent, folder.resolve())
                folder.rename(home/'moved')
                with self.assertRaises(ValueError):
                    menu.manual_export(home, 'device', config, '', True)
                self.assertFalse(folder.exists())


if __name__ == '__main__':
    unittest.main()
