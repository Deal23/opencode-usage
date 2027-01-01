import os
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from opencode_usage import actions, core, menu, sync


class SnapshotExportTests(unittest.TestCase):
    def test_snapshot_info_reuses_verified_stamp_without_another_stat(self):
        from opencode_usage.files import file_stamp, snapshot_file_info
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/'snapshot.json'
            path.write_bytes(b'{}')
            stamp = file_stamp(path)
            with patch.object(Path, 'stat', side_effect=AssertionError('unexpected metadata lookup')):
                self.assertEqual(snapshot_file_info(path, stamp), {'format':'json', 'bytes':2})

    def test_deeply_nested_snapshot_is_reported_as_invalid_input(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/'nested.snapshot.json'
            path.write_text('['*10000 + '0' + ']'*10000, encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '嵌套过深'):
                core.read_snapshot(path)

    def test_auto_export_rechecks_once_when_ctime_settles(self):
        for compressed in (False, True):
            with self.subTest(compressed=compressed), TemporaryDirectory() as tmp, patch.object(actions, 'notice'):
                home = Path(tmp); ledger = home/'ledger.db'
                core.store([], ledger)
                config = dict(device_name='local', compress_exports=compressed)
                stamp = actions.file_stamp
                seen = []

                def delayed_ctime(path):
                    current = stamp(path)
                    if not seen:
                        seen.append(path)
                        return (*current[:4], current[4] + 1, current[5])
                    return current

                with patch.object(actions, 'file_stamp', side_effect=delayed_ctime), \
                     patch.object(sync, 'read_publication', wraps=sync.read_publication) as read:
                    latest = Path(actions.auto_export(home, ledger, 'local', config)['export'])
                self.assertEqual(seen, [latest])
                self.assertEqual(read.call_count, 2)
                self.assertTrue(actions.auto_export(home, ledger, 'local', config)['export_reused'])

    def test_unstable_new_export_preserves_previous_file_and_receipt(self):
        for change, reason, count in [('churn', '时间戳持续变化', 2), ('replace', '被替换', 1),
                                      ('corrupt', '内容哈希无效', 2), ('rewrite_time', '导出时间在校验时发生变化', 2)]:
            with self.subTest(change=change), TemporaryDirectory() as tmp, patch.object(actions, 'notice'):
                home = Path(tmp); ledger = home/'ledger.db'; config = dict(device_name='local')
                core.store([], ledger)
                old = Path(actions.auto_export(home, ledger, 'local', config)['export'])
                receipt = (home/'menu-config.json').read_bytes()
                old_bytes = old.read_bytes()
                config['compress_exports'] = False  # Force a new, plain JSON file.
                read = sync.read_publication
                seen = []

                def read_then_change(path, device):
                    if path == old:
                        return read(path, device)
                    seen.append(path)
                    self.assertLessEqual(len(seen), count)
                    info = read(path, device)
                    if len(seen) == 1 or change == 'churn':
                        st = path.stat()
                        if change == 'replace':
                            other = home/'replacement'
                            other.write_bytes(path.read_bytes())
                            other.replace(path)  # Same bytes and size, different file.
                        elif change == 'corrupt':
                            path.write_bytes(path.read_bytes().replace(b'"device_name":"local"', b'"device_name":"other"'))
                        elif change == 'rewrite_time':
                            # exported_at is not part of the payload hash. Keep the size too.
                            ts = info['exported_at'].encode('ascii')
                            path.write_bytes(path.read_bytes().replace(ts, b'1000' + ts[4:]))
                        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 4_000_000_000))
                    return info

                with patch.object(sync, 'read_publication', side_effect=read_then_change), self.assertRaisesRegex(ValueError, reason):
                    actions.auto_export(home, ledger, 'local', config)
                self.assertEqual(len(seen), count)
                self.assertEqual(old.read_bytes(), old_bytes)
                self.assertEqual((home/'menu-config.json').read_bytes(), receipt)
                self.assertEqual(config['last_auto_export']['path'], str(old))

    def test_paths_privacy_and_existing_file(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp)
            ledger = home/'ledger.db'
            with closing(core.connect(ledger)):
                pass
            with patch.object(core, 'DEFAULT_LEDGER', ledger):
                default = actions.export_snapshot(home, 'device', 'local')
                self.assertEqual(default.parent, (home/'manual-exports').resolve())
                self.assertTrue(default.name.endswith('.snapshot.json.gz'))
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
            config = {'device_name': 'local'}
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
                uncompressed = menu.manual_export(home, 'device', config, '', False)
                self.assertTrue(uncompressed.name.endswith('.snapshot.json'))
                self.assertEqual(uncompressed.read_bytes()[:1], b'{')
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
            config = {'device_name': 'local', 'compress_exports': False}
            with closing(core.connect(ledger)):
                pass
            with patch.object(actions, 'notice'):
                old = Path(actions.auto_export(home, ledger, 'local', config)['export'])
                self.assertEqual(old.suffix, '.json')
                unknown = folder/'keep.snapshot.json.gz'
                damaged = folder/'usage-local-20260101-120001.snapshot.json.gz'
                unknown.write_bytes(b'user file')
                damaged.write_bytes(b'not gzip')
                config['compress_exports'] = True
                result = actions.auto_export(home, ledger, 'local', config)
                compressed = Path(result['export'])
                self.assertEqual(result['export_info'], {'format': 'gzip', 'bytes': compressed.stat().st_size})
                self.assertTrue(compressed.name.endswith('.snapshot.json.gz'))
                self.assertEqual(core.read_snapshot(compressed)['device'], 'local')
                self.assertFalse(old.exists())
                self.assertTrue(actions.auto_export(home, ledger, 'local', config)['export_reused'])
                config['compress_exports'] = False
                plain = Path(actions.auto_export(home, ledger, 'local', config)['export'])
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

    def test_custom_export_reuses_verified_file_across_cli_sync_but_never_prunes(self):
        from opencode_usage import automation, interaction
        with TemporaryDirectory() as tmp, patch.object(actions, 'notice'):
            root = Path(tmp)
            home, folder = root/'home', root/'chosen'
            folder.mkdir()
            config = dict(device_name='local', export_dir=str(folder), auto_discover_db=False)
            ledger = home/'ledger.db'
            row = dict(zip(core.FIELDS, ('m', 's', 1000, 'p', 'm', 1, 0, 0, 0, 0, 0)))
            core.store([row], ledger)
            with patch.object(Path, 'home', return_value=root), patch.object(core, 'DEFAULT_LEDGER', ledger):
                first = Path(menu.refresh(config, 'local', home)['export'])
                before = first.read_bytes(), first.stat().st_mtime_ns
                cli = automation.refresh(config, 'local', home, open_report=False)
                self.assertNotIn('export', cli)  # CLI sync still doesn't make a full private export.
                self.assertEqual(cli['timings_ms']['local_export'], 0)
                config = interaction.configuration(home)  # Simulate reopening the menu.
                second = menu.refresh(config, 'local', home)
                self.assertTrue(second['export_reused'])
                self.assertEqual(Path(second['export']), first)
                self.assertEqual((first.read_bytes(), first.stat().st_mtime_ns), before)
                with closing(core.connect(ledger)) as db, db:
                    core.metadata_schema(db)
                    db.execute("INSERT INTO session_meta(session_id,title) VALUES ('s','new title')")
                third = menu.refresh(config, 'local', home)
                self.assertFalse(third['export_reused'])  # Same row count, different metadata.
                latest = Path(third['export'])
                self.assertEqual(core.read_snapshot(latest)['sessions'][0]['title'], 'new title')
                self.assertEqual(set(folder.resolve().iterdir()), {first, latest})
                self.assertEqual(first.read_bytes(), before[0])
                config['exchange'] = str(folder)
                with self.assertRaisesRegex(ValueError, '交换目录'):
                    actions.auto_export(home, ledger, 'local', config)  # No cache hit in a newly shared folder.
                del config['exchange']
                config.pop('export_dir')
                moved = actions.auto_export(home, ledger, 'local', config)
                self.assertFalse(moved['export_reused'])
                self.assertEqual(Path(moved['export']).parent, (home/'exports').resolve())
                self.assertEqual(set(folder.resolve().iterdir()), {first, latest})

    def test_custom_retention_requires_local_receipts_and_survives_reopening(self):
        with TemporaryDirectory() as tmp, patch.object(actions, 'notice'):
            home = Path(tmp).resolve(); ledger = home/'ledger.db'; folder = home/'chosen'
            folder.mkdir(); core.store([], ledger)
            config = dict(device_name='local', export_dir=str(folder))

            def export():
                return Path(actions.auto_export(home, ledger, 'local', config)['export'])

            first = export()
            config['compress_exports'] = False
            second = export()
            config['compress_exports'] = True
            third = export()
            # Manual export can have exactly the same naming pattern as an automatic one.
            with patch.object(core, 'DEFAULT_LEDGER', ledger):
                manual = actions.export_snapshot(home, 'local', 'local', str(folder))
            archive = folder/'usage-local-20200101-000000.snapshot.json.gz'
            archive.write_bytes(first.read_bytes())
            replaced = folder/'replacement'
            replaced.write_bytes(second.read_bytes()); replaced.replace(second)
            config = menu.configuration(home)
            self.assertEqual(set(folder.iterdir()), {first, second, third, manual, archive})
            config['keep_latest_custom_export'] = True
            self.assertTrue(actions.auto_export(home, ledger, 'local', config)['export_reused'])
            self.assertEqual(set(folder.iterdir()), {second, third, manual, archive})
            config['compress_exports'] = False
            latest = export()
            self.assertEqual(set(folder.iterdir()), {latest, second, manual, archive})
            # Disabling again leaves even fully verified older exports untouched.
            config.update(keep_latest_custom_export=False, compress_exports=True)
            self.assertNotEqual(export(), latest)
            self.assertTrue(latest.is_file())

    def test_custom_cleanup_revalidates_history_not_just_saved_stamps(self):
        with TemporaryDirectory() as tmp, patch.object(actions, 'notice'):
            home = Path(tmp).resolve(); ledger = home/'ledger.db'; folder = home/'chosen'
            folder.mkdir(); core.store([], ledger)
            config = dict(device_name='local', export_dir=str(folder), keep_latest_custom_export=True)
            latest = Path(actions.auto_export(home, ledger, 'local', config)['export'])
            data = core.read_snapshot(latest)
            history = config['last_auto_export']['history']
            foreign = dict(data, device='other')
            foreign['content_hash'] = core.content_hash(foreign)
            for i, candidate in enumerate([foreign, dict(data, content_hash='damaged'),
                                           dict(data, exported_at='2099-01-01T00:00:00+00:00'), data]):
                # Even inconsistent or stale local state cannot authorize deletion out of scope.
                name = f'usage-local-20200101-00000{i}.snapshot.json'
                if i == 3:
                    name = '../' + name
                path = folder/name
                core.atomic_json(path, candidate)
                history[name] = dict(stamp=list(actions.file_stamp(path)), exported_at=candidate['exported_at'],
                                     content_hash=candidate['content_hash'])
            before = {name: (folder/name).read_bytes() for name in history}
            self.assertTrue(actions.auto_export(home, ledger, 'local', config)['export_reused'])
            for name, blob in before.items():
                self.assertEqual((folder/name).read_bytes(), blob)

    def test_custom_retention_does_not_use_failed_publication_or_follow_links(self):
        import os
        with TemporaryDirectory() as tmp, patch.object(actions, 'notice'):
            home = Path(tmp).resolve(); ledger = home/'ledger.db'; folder = home/'chosen'
            folder.mkdir(); core.store([], ledger)
            config = dict(device_name='local', export_dir=str(folder), keep_latest_custom_export=True)
            old = Path(actions.auto_export(home, ledger, 'local', config)['export'])
            config['compress_exports'] = False
            write = core.atomic_json
            def fail_receipt(path, *args, **kwargs):
                if path.name == 'menu-config.json':
                    raise OSError('disk full')
                return write(path, *args, **kwargs)
            with patch.object(core, 'atomic_json', side_effect=fail_receipt), self.assertRaises(OSError):
                actions.auto_export(home, ledger, 'local', config)
            self.assertTrue(old.exists())
            alias = home/'alias'
            try:
                alias.symlink_to(folder, target_is_directory=True)
                os.link(old, home/'archived-copy')
            except OSError as exc:
                self.skipTest(f'Links unavailable: {exc}')
            config['export_dir'] = str(alias)
            second = Path(actions.auto_export(home, ledger, 'local', config)['export'])
            config['compress_exports'] = True
            actions.auto_export(home, ledger, 'local', config)
            self.assertTrue(second.exists())  # No pruning through a directory alias.
            self.assertTrue(old.samefile(home/'archived-copy'))
            config['export_dir'] = str(folder)
            actions.auto_export(home, ledger, 'local', config)
            self.assertFalse(second.exists())
            self.assertTrue(old.samefile(home/'archived-copy'))

    def test_custom_retention_terminal_opt_in_is_scoped_to_chosen_directory(self):
        with TemporaryDirectory() as tmp, patch.object(menu, 'notice'):
            home = Path(tmp); folder = home/'chosen'; folder.mkdir()
            config = dict(device_name='local')
            with patch.object(menu, 'prompt', side_effect=['4', '2', str(folder), '4', 'n', '0']):
                menu.preferences(home, config)
            self.assertFalse(menu.configuration(home).get('keep_latest_custom_export', False))
            with patch.object(menu, 'prompt', side_effect=['4', 'y', '0']):
                menu.preferences(home, config)
            self.assertIs(menu.configuration(home)['keep_latest_custom_export'], True)
            with patch.object(menu, 'prompt', side_effect=['2', str(home), '0']):
                menu.preferences(home, config)
            self.assertFalse(menu.configuration(home).get('keep_latest_custom_export', False))
            core.atomic_json(home/'menu-config.json', dict(config, keep_latest_custom_export='false'))
            with self.assertRaisesRegex(ValueError, 'keep_latest_custom_export'):
                menu.configuration(home)

    def test_modified_or_missing_auto_export_is_never_reused_or_pruned(self):
        with TemporaryDirectory() as tmp, patch.object(actions, 'notice'):
            home = Path(tmp); ledger = home/'ledger.db'
            config = {'device_name': 'local'}
            core.store([], ledger)
            def export():
                return actions.auto_export(home, ledger, 'local', config)
            first = Path(export()['export'])
            changed = core.read_snapshot(first)
            changed['device_name'] = 'edited'  # Intentionally leave the old content_hash header.
            core.atomic_json(first, changed, compress=True)
            before = first.read_bytes()
            second = export()
            self.assertFalse(second['export_reused'])
            self.assertEqual(first.read_bytes(), before)
            Path(second['export']).unlink()
            third = export()
            self.assertFalse(third['export_reused'])
            self.assertTrue(Path(third['export']).is_file())
            self.assertEqual(first.read_bytes(), before)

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
            with patch.object(menu, 'notice') as notice, patch.object(menu, 'prompt', side_effect=['3', '0']):
                menu.preferences(home, config)
            notice.assert_any_call('[3] 压缩本地导出（gzip）：开')
            notice.assert_any_call('[3] 压缩本地导出（gzip）：关')
            config = menu.configuration(home)  # Reopening preserves the explicit opt-out.
            self.assertIs(config['compress_exports'], False)
            with patch.object(menu, 'notice'), patch.object(menu, 'prompt', side_effect=['7', 'n', '0']):
                menu.sync_preferences(home, config)
            self.assertFalse(config.get('compress_snapshots', False))
            with patch.object(menu, 'notice'), patch.object(menu, 'prompt', side_effect=['7', 'y', '0']):
                menu.sync_preferences(home, config)
            self.assertTrue(config['compress_snapshots'])
            self.assertIs(config['compress_exports'], False)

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
