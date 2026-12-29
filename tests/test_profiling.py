import importlib.util
import io
import json
import math
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from opencode_usage import automation, core, profiling, safety
from opencode_usage.workspace import state_path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts' / 'performance_baseline.py'
SPEC = importlib.util.spec_from_file_location('performance_baseline', SCRIPT)
performance_baseline = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(performance_baseline)


def write_source(path, count=1):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('CREATE TABLE session_message ('
                   'id TEXT, session_id TEXT, time_created INTEGER, type TEXT, data TEXT)')
        for index in range(count):
            created = 1767225600000 + index * 1000
            data = {
                'role': 'assistant',
                'model': {'providerID': 'benchmark', 'id': 'model'},
                'tokens': {'input': 1000, 'output': 100, 'cache': {'read': 20}},
                'cost': 0.01,
                'time': {'created': created},
            }
            db.execute('INSERT INTO session_message VALUES (?,?,?,?,?)',
                       (f'message-{index}', 'session', created, 'assistant',
                        json.dumps(data, separators=(',', ':'))))


def ledger_row(index=0):
    return dict(zip(core.FIELDS, (
        f'message-{index}', 'session', 1767225600000 + index * 1000,
        'benchmark', 'model', 1000, 100, 0, 20, 0, 0.01,
    )))


class ProfilingHelperTests(unittest.TestCase):
    def test_stage_timer_records_nonnegative_milliseconds(self):
        timer = profiling.StageTimer(('collect', 'total'))
        with timer.stage('collect'):
            pass
        timings = timer.finish()
        self.assertEqual(set(timings), {'collect', 'total'})
        for value in timings.values():
            self.assertIsInstance(value, (int, float))
            self.assertGreaterEqual(value, 0)

    def test_stage_timer_uses_clock_delta_and_finishes_once(self):
        with patch('opencode_usage.profiling.perf_counter', side_effect=[10.0, 10.125, 11.0, 12.0]):
            timer = profiling.StageTimer(('collect', 'total'))
            with timer.stage('collect'):
                pass
            timings = timer.finish()
            self.assertEqual(timer.finish(), timings)
        self.assertEqual(timings['collect'], 875.0)
        self.assertEqual(timings['total'], 2000.0)

    def test_timing_failure_does_not_fail_the_measured_operation(self):
        called = []
        with patch('opencode_usage.profiling.perf_counter', side_effect=RuntimeError('clock unavailable')):
            timer = profiling.StageTimer(('collect', 'total'))
            with timer.stage('collect'):
                called.append(True)
            timings = timer.finish()
        self.assertEqual(called, [True])
        self.assertEqual(timings, {'collect': 0.0, 'total': 0.0})

    def test_nonfinite_and_backward_clocks_serialize_as_finite_numbers(self):
        for readings in (float('nan'), float('inf'), [10.0, 9.0, 8.0, 7.0]):
            with self.subTest(readings=readings):
                options = ({'return_value': readings} if isinstance(readings, float) else
                           {'side_effect': readings})
                with patch('opencode_usage.profiling.perf_counter', **options):
                    timer = profiling.StageTimer(('collect', 'total'))
                    with timer.stage('collect'):
                        pass
                    timings = timer.finish()
                json.dumps(timings, allow_nan=False)
                self.assertEqual(timings, {'collect': 0.0, 'total': 0.0})


class RefreshTimingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / 'workspace'
        self.home.mkdir()
        self.fake_home = self.root / 'home'
        self.fake_home.mkdir()
        self.source = self.root / 'source.db'
        self.ledger = self.home / 'ledger.db'
        write_source(self.source)

    def run_refresh(self, source=None, **options):
        config = {'db': str(source or self.source), 'device_name': 'test', **options}
        with patch.object(core, 'DEFAULT_LEDGER', self.ledger), \
             patch.object(Path, 'home', return_value=self.fake_home), \
             patch('sys.stdout', io.StringIO()):
            return automation.refresh(config, 'test', self.home, open_report=False)

    def assert_timings(self, timings, stages):
        self.assertEqual(set(timings), set(stages))
        for value in timings.values():
            self.assertIsInstance(value, (int, float))
            self.assertTrue(math.isfinite(value))
            self.assertGreaterEqual(value, 0)
        self.assertGreaterEqual(timings['total'], 0)

    def test_refresh_result_and_last_sync_include_all_stage_timings(self):
        result = self.run_refresh()
        self.assertTrue(result['ok'], result.get('errors'))
        self.assertEqual(result['records'], 1)
        self.assert_timings(result['timings_ms'], automation.REFRESH_TIMING_STAGES)
        last_sync = json.loads(state_path(self.home, 'last-sync.json').read_text(encoding='utf-8'))
        self.assertEqual(last_sync['timings_ms'], result['timings_ms'])

    def test_refresh_reports_only_this_runs_publication_size(self):
        exchange = self.root/'exchange'
        for encoding, suffix in (('json', '.json'), ('gzip', '.json.gz')):
            with self.subTest(encoding=encoding):
                result = self.run_refresh(exchange=str(exchange), compress_snapshots=encoding == 'gzip')
                path = exchange/('test.snapshot' + suffix)
                self.assertTrue(result['ok'], result.get('errors'))
                self.assertEqual(result['published'], dict(format=encoding, bytes=path.stat().st_size))
                last = json.loads(state_path(self.home, 'last-sync.json').read_text(encoding='utf-8'))
                self.assertEqual(last['published'], result['published'])
        with patch('opencode_usage.sync.publish', side_effect=OSError('disk full')):
            failure = self.run_refresh(exchange=str(exchange))
        self.assertFalse(failure['ok'])
        self.assertNotIn('published', failure)
        self.assertNotIn('published', self.run_refresh())  # Exchange disabled; don't reuse a previous result.

    def test_failed_first_collection_still_persists_timings(self):
        result = self.run_refresh(self.root / 'missing.db')
        self.assertFalse(result['ok'])
        self.assert_timings(result['timings_ms'], automation.REFRESH_TIMING_STAGES)
        last_sync = json.loads(state_path(self.home, 'last-sync.json').read_text(encoding='utf-8'))
        self.assertEqual(last_sync['timings_ms'], result['timings_ms'])

    def test_doctor_result_includes_check_timings_and_scale(self):
        core.store([ledger_row()], self.ledger)
        backup = safety.backup(self.home, 'test')
        report = self.home / 'reports' / 'report.html'
        report.parent.mkdir()
        report.write_bytes(b'<html>synthetic report</html>')
        exchange = self.root / 'exchange'
        exchange.mkdir()
        result = automation.diagnose(self.home, {'db': str(self.source), 'exchange': str(exchange)})
        self.assertTrue(result['ok'], result.get('checks'))
        self.assert_timings(result['timings_ms'], automation.DIAGNOSE_TIMING_STAGES)
        self.assertEqual(result['workspace'], str(self.home))
        self.assertEqual([check['name'] for check in result['checks']], ['source', 'ledger', 'exchange'])
        scale = result['scale']
        self.assertEqual(set(scale), set(automation.SCALE_METRIC_FIELDS))
        self.assertTrue(scale['ledger_exists'])
        self.assertEqual(scale['ledger_bytes'], self.ledger.stat().st_size)
        self.assertEqual(scale['ledger_rows'], 1)
        self.assertTrue(scale['report_exists'])
        self.assertEqual(scale['report_html_bytes'], report.stat().st_size)
        self.assertEqual(scale['backup_count'], 1)
        self.assertEqual(scale['backup_bytes'], backup.stat().st_size)

    def test_doctor_reports_sqlite_reusable_pages_without_compacting(self):
        with closing(sqlite3.connect(self.ledger)) as db:
            db.execute('PRAGMA auto_vacuum=NONE')
            db.execute('CREATE TABLE scratch (payload BLOB)')
            db.execute('INSERT INTO scratch VALUES(zeroblob(1048576))')
            db.execute('DROP TABLE scratch')
            db.commit()
        core.store([ledger_row()], self.ledger)
        with closing(core.readonly(self.ledger)) as db:
            expected = db.execute('PRAGMA page_size').fetchone()[0] * db.execute('PRAGMA freelist_count').fetchone()[0]
        self.assertGreater(expected, 0)
        before = self.ledger.read_bytes()
        result = automation.diagnose(self.home, {'db': str(self.source)})
        self.assertTrue(result['ok'], result['checks'])
        self.assertEqual(result['scale']['ledger_free_bytes'], expected)
        self.assertEqual(result['scale']['ledger_rows'], 1)
        self.assertEqual(self.ledger.read_bytes(), before)
        # Optional page information may be disabled by an SQLite authorizer.
        with closing(core.readonly(self.ledger)) as db:
            db.set_authorizer(lambda action, *args: sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_PRAGMA else sqlite3.SQLITE_OK)
            self.assertIsNone(automation._ledger_free_bytes(db))

    def test_doctor_counts_stored_backup_bytes_not_the_expanded_size(self):
        core.store([ledger_row()], self.ledger)
        plain = safety.backup(self.home, 'old')
        core.atomic_json(self.home/'menu-config.json', {'compress_backups': True})
        compressed = safety.backup(self.home, 'new')
        scale = automation.diagnose(self.home, {'db': str(self.source)})['scale']
        self.assertTrue(compressed.name.endswith('.db.gz'))
        self.assertEqual(scale['backup_count'], 2)
        self.assertEqual(scale['backup_bytes'], plain.stat().st_size + compressed.stat().st_size)
        self.assertEqual(scale['ledger_bytes'], self.ledger.stat().st_size)

    def test_doctor_scale_metrics_are_best_effort(self):
        core.store([ledger_row()], self.ledger)
        (self.home / 'backups').write_text('not a directory', encoding='utf-8')
        report = self.home / 'reports' / 'report.html'
        report.mkdir(parents=True)
        result = automation.diagnose(self.home, {'db': str(self.source)})
        self.assertTrue(result['ok'], result.get('checks'))
        scale = result['scale']
        self.assertEqual(scale['ledger_rows'], 1)
        self.assertTrue(scale['report_exists'])
        self.assertIsNone(scale['report_html_bytes'])
        self.assertIsNone(scale['backup_count'])
        self.assertIsNone(scale['backup_bytes'])

    def test_doctor_reports_missing_scale_artifacts(self):
        result = automation.diagnose(self.home, {'db': str(self.source)})
        self.assertTrue(result['ok'], result.get('checks'))
        scale = result['scale']
        self.assertFalse(scale['ledger_exists'])
        self.assertIsNone(scale['ledger_bytes'])
        self.assertIsNone(scale['ledger_rows'])
        self.assertIsNone(scale['ledger_free_bytes'])
        self.assertFalse(scale['report_exists'])
        self.assertIsNone(scale['report_html_bytes'])
        self.assertEqual(scale['backup_count'], 0)
        self.assertEqual(scale['backup_bytes'], 0)

    def test_doctor_does_not_follow_symlink_for_ledger_metrics(self):
        real = self.root/'other.db'
        core.store([ledger_row()], real)
        try:
            self.ledger.symlink_to(real)
        except OSError as exc:
            self.skipTest(f'symlinks unavailable: {exc}')
        result = automation.diagnose(self.home, {'db': str(self.source)})
        self.assertFalse(result['ok'])
        self.assertIsNone(result['scale']['ledger_bytes'])
        self.assertIsNone(result['scale']['ledger_rows'])
        self.assertIsNone(result['scale']['ledger_free_bytes'])

    def test_doctor_rejects_unrelated_sqlite_schema(self):
        with closing(sqlite3.connect(self.ledger)) as db, db:
            db.execute('CREATE TABLE other (value TEXT)')
        result = automation.diagnose(self.home, {'db': str(self.source)})
        self.assertFalse(result['ok'])
        ledger = next(check for check in result['checks'] if check['name'] == 'ledger')
        self.assertFalse(ledger['ok'])
        self.assertIn('表结构', ledger['error'])
        self.assertTrue(result['scale']['ledger_exists'])
        self.assertGreater(result['scale']['ledger_bytes'], 0)
        self.assertIsNone(result['scale']['ledger_rows'])

    def test_diagnostic_bundle_includes_only_safe_scale_and_timings(self):
        core.store([ledger_row()], self.ledger)
        path = automation.diagnostic_bundle(self.home, {'db': str(self.source)})
        text = path.read_text(encoding='utf-8')
        bundle = json.loads(text)
        self.assertEqual(set(bundle['scale']), set(automation.SCALE_METRIC_FIELDS))
        self.assertEqual(set(bundle['timings_ms']), set(automation.DIAGNOSE_TIMING_STAGES))
        self.assertNotIn(str(self.home), text)
        self.assertNotIn(str(self.source), text)


class PerformanceBaselineTests(unittest.TestCase):
    def test_synthetic_rows_are_deterministic(self):
        first = list(performance_baseline.synthetic_rows(3))
        second = list(performance_baseline.synthetic_rows(3))
        self.assertEqual(first, second)
        self.assertEqual([row['message_id'] for row in first],
                         ['message-00000000', 'message-00000001', 'message-00000002'])

    def test_quick_mode_selects_smoke_sizes(self):
        payload = {'mode': 'quick', 'sizes': list(performance_baseline.QUICK_SIZES), 'results': []}
        with patch.object(performance_baseline, 'run_benchmark', return_value=payload) as run, \
             patch('sys.stdout', io.StringIO()) as output:
            self.assertEqual(performance_baseline.main(['--quick']), 0)
        run.assert_called_once_with(performance_baseline.QUICK_SIZES)
        self.assertEqual(json.loads(output.getvalue()), payload)

    def test_repeated_rows_option_matches_documented_command(self):
        payload = {'mode': 'custom', 'sizes': [10, 20], 'results': []}
        with patch.object(performance_baseline, 'run_benchmark', return_value=payload) as run, \
             patch('sys.stdout', io.StringIO()):
            self.assertEqual(performance_baseline.main(['--rows', '10', '--rows', '20']), 0)
        run.assert_called_once_with((10, 20))

    def test_benchmark_reports_rows_sizes_backups_and_stage_timings(self):
        with patch('opencode_usage.safety.restore', side_effect=AssertionError('must not restore')):
            payload = performance_baseline.run_benchmark((2, 3))
        self.assertEqual(payload['mode'], 'custom')
        self.assertEqual(payload['sizes'], [2, 3])
        self.assertEqual(len(payload['results']), 2)
        for expected, result in zip((2, 3), payload['results']):
            self.assertTrue(result['ok'], result.get('errors'))
            self.assertEqual(result['rows'], expected)
            self.assertEqual(result['source_rows'], expected)
            self.assertEqual(result['ledger_rows'], expected)
            self.assertEqual(result['report_rows'], expected)
            self.assertGreater(result['ledger_bytes'], 0)
            self.assertGreater(result['report_html_bytes'], 0)
            self.assertEqual(result['backup_count'], 1)
            self.assertGreater(result['backup_bytes'], 0)
            self.assertTrue(result['backup_verify_ok'])
            self.assertGreaterEqual(result['backup_verify_ms'], 0)
            self.assertTrue(math.isfinite(result['backup_verify_ms']))
            self.assertGreaterEqual(result['prepare_ms'], 0)
            self.assertEqual(set(result['timings_ms']), set(automation.REFRESH_TIMING_STAGES))
            for value in result['timings_ms'].values():
                self.assertTrue(math.isfinite(value))
                self.assertGreaterEqual(value, 0)
            json.dumps(result, allow_nan=False)


if __name__ == '__main__':
    unittest.main()
