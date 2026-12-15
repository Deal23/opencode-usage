import csv
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing

from opencode_usage import __version__, core


class CliSafetyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.ledger = self.home/'work/ledger.db'
        self.env = dict(os.environ, HOME=tmp.name, USERPROFILE=tmp.name, TMPDIR=tmp.name, ZDOTDIR=tmp.name,
                        TEMP=tmp.name, TMP=tmp.name, XDG_DATA_HOME=str(self.home/'xdg'), APPDATA=str(self.home/'appdata'),
                        LOCALAPPDATA=str(self.home/'localappdata'), PYTHONDONTWRITEBYTECODE='1',
                        PYTHONPATH=str(Path(core.__file__).resolve().parents[1]))

    def cli(self, *args, code=0, entry=('-m', 'opencode_usage'), input_text=''):
        result = subprocess.run([sys.executable, *entry, *map(str, args)],
                                cwd=self.home, env=self.env, input=input_text, capture_output=True, encoding='utf-8')
        self.assertEqual(result.returncode, code, result.stderr + result.stdout)
        return result

    def ocu(self, *args, **kwargs):
        # PyInstaller executes this launcher as a script, not a package module.
        return self.cli(*args, entry=(Path(core.__file__).with_name('standalone.py'),), **kwargs)

    def test_ocu_without_arguments_opens_menu(self):
        core.atomic_json(self.home/'.local/share/ocusage/menu-config.json', {'device_name': 'test', 'check_updates': False})
        self.assertIn('[1] 刷新', self.ocu(input_text='0\n').stdout)

    def test_ocu_arguments_use_cli_without_initializing_workspace(self):
        self.assertIn('collect', self.ocu('--help').stdout)
        self.assertEqual(self.ocu('--version').stdout.strip(), f'ocusage {__version__}')
        listed = json.loads(self.ocu('backup', 'list', '--workspace', self.home, '--json').stdout)
        self.assertEqual(listed['workspace'], str(self.home))
        self.assertIn('not-a-command', self.ocu('not-a-command', code=2).stderr)
        self.assertFalse((self.home/'.local/share/ocusage').exists())
        self.assertFalse((self.home/'.config/ocusage').exists())

    def test_export_rejects_ledger_aliases_and_transaction_files(self):
        core.store([], self.ledger)
        before = self.ledger.read_bytes()
        link = self.home/'snapshot.json'
        os.link(self.ledger, link)
        wal, shm, journal = [Path(str(self.ledger) + suffix) for suffix in ('-wal', '-shm', '-journal')]
        shm.write_bytes(b'preserve this transaction file')
        side_link = self.home/'linked-shm.json'
        os.link(shm, side_link)
        for target in (self.ledger.parent/'../work/ledger.db', link, wal, shm, journal, side_link, Path(str(link) + '-wal')):
            with self.subTest(target=target):
                result = self.cli('export', '--ledger', self.ledger, '--device', 'test', '--output', target, code=1)
                self.assertIn('不能覆盖', result.stderr)
                self.assertEqual(self.ledger.read_bytes(), before)
        self.assertTrue(link.samefile(self.ledger))
        self.assertTrue(side_link.samefile(shm))
        self.assertEqual(shm.read_bytes(), b'preserve this transaction file')
        self.assertFalse(wal.exists() or journal.exists())

    def test_unavailable_workspace_does_not_block_explicit_paths_or_help(self):
        missing = self.home/'unmounted/workspace'
        pointer = self.home/'.config/ocusage/workspace.json'
        core.atomic_json(pointer, {'workspace': str(missing)})
        core.store([], self.ledger)
        self.assertEqual(self.cli('--version').stdout.strip(), f'ocusage {__version__}')
        self.assertIn('collect', self.cli('--help').stdout)
        listed = json.loads(self.cli('backup', 'list', '--workspace', self.ledger.parent, '--json').stdout)
        self.assertEqual(listed['workspace'], str(self.ledger.parent))
        self.cli('export', '--ledger', self.ledger, '--device', 'test', '--output', 'snapshot.json')
        self.assertIn('工作目录不可用', self.cli('backup', 'list', code=1).stderr)
        self.assertIn('工作目录不可用', self.cli('collect', code=1).stderr)
        self.assertFalse(json.loads(self.cli('status', '--json', code=1).stdout)['ok'])
        self.assertFalse(missing.exists())
        self.assertFalse((self.home/'.local/share/ocusage').exists())
        core.atomic_json(pointer, {'workspace': str(self.ledger.parent)})
        self.cli('export', '--device', 'test', '--output', 'implicit.json')

    def test_collect_uses_config_then_discovery_unless_db_is_explicit(self):
        xdg = self.home/'xdg/opencode/opencode.db'
        configured, explicit = self.home/'custom.db', self.home/'explicit.db'
        for path, mid in ((xdg, 'xdg'), (configured, 'configured'), (explicit, 'explicit')):
            path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(path)) as db, db:
                db.execute('CREATE TABLE session_message(id, session_id, time_created, type, data)')
                db.execute("INSERT INTO session_message VALUES (?, 's', 1, 'assistant', '{}')", (mid,))
        command = ('collect', '--ledger', self.ledger)
        self.cli(*command)
        core.atomic_json(self.ledger.parent/'menu-config.json', {'db': str(configured)})
        self.cli(*command)
        configured.unlink()
        self.assertIn(str(configured), self.cli(*command, code=1).stderr)
        self.cli(*command, '--db', explicit)
        with closing(core.readonly(self.ledger)) as db:
            self.assertEqual({mid for mid, in db.execute('SELECT message_id FROM usage')},
                             {'xdg', 'configured', 'explicit'})

    def test_report_preserves_inputs_including_companion_outputs(self):
        source = self.home/'total.csv'  # Snapshots need not have a .json extension.
        core.atomic_json(source, dict(format='ocusage-snapshot', version=2, device='test', records=[]))
        before = source.read_bytes()
        self.cli('report', source, '--output', source, code=1)
        self.cli('report', source, '--output', 'report.html', '--csv', code=1)
        core.store([], self.ledger)
        core.atomic_json(self.home/'.config/ocusage/workspace.json', {'workspace': str(self.ledger.parent)})
        ledger_before = self.ledger.read_bytes()
        self.cli('report', source, '--output', self.ledger, code=1)
        self.assertEqual(self.ledger.read_bytes(), ledger_before)
        self.assertEqual(source.read_bytes(), before)
        self.assertFalse((self.home/'report.html').exists())

    def test_offline_aggregate_and_report_keep_each_usage_high_water(self):
        first = dict(zip(core.FIELDS, ('m', 's', 1, 'p', 'model', 8, 1, 3, 1, 5, 0.25)))
        second = dict(first, input=2, output=4, reasoning=1, cache_read=6, cache_write=0, cost=0.5)
        expected = dict(first, output=4, cache_read=6, cost=0.5)
        a, b = self.home/'a.json', self.home/'b.json'
        for path, row in ((a, first), (b, second)):
            core.atomic_json(path, dict(format='ocusage-snapshot', version=2, device='test', records=[row]))
        for paths in ((a, b), (b, a)):
            self.assertEqual(core.aggregate(paths), ([expected], []))
            self.cli('report', *paths, '--output', 'report.html', '--csv')
            with (self.home/'total.csv').open(encoding='utf-8-sig', newline='') as stream:
                reported, = csv.DictReader(stream)
            for key in (*core.COUNTS, 'cost'):
                self.assertEqual(reported[key], str(expected[key]))
