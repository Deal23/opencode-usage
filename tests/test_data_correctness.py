import csv
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from opencode_usage import core, dashboard, prices, reference_costs, reporting, safety
from opencode_usage.price_migration import deepseek_rules


def row(mid='m', provider='p', model='model', **changes):
    value = dict(zip(core.FIELDS, (
        mid, 'session', 1794960000000, provider, model,
        1_000_000, 0, 0, 0, 0, 0,
    )))
    value.update(changes)
    return value


class PriceIndexTests(unittest.TestCase):
    def test_index_uses_latest_effective_rule_without_scanning_other_models(self):
        settings = dict(reporting.DEFAULTS, timezone_offset=0, tz=timezone.utc, prices=[
            dict(provider='p', model='model', effective_from='2026-06-01', input=9),
            dict(provider='other', model='model', effective_from='2026-01-01', input=99),
            dict(provider='p', model='model', effective_from='2026-01-01', input=2),
        ])
        index = reporting.price_rule_index(settings)
        self.assertEqual([rule['input'] for rule in index[('p', 'model')]], [2, 9])
        amount, missing = dashboard.estimate(row(), {}, settings, price_index=index)
        self.assertFalse(missing)
        self.assertEqual(amount, 9)


class EstimateOverflowTests(unittest.TestCase):
    def test_overflow_is_missing_and_existing_poison_is_retried(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            ledger = home / 'ledger.db'
            record = row(input=1_000_000_000)
            core.store([record], ledger)
            rule = dict(provider='p', model='model', effective_from='2026-01-01', input=1e308)
            core.atomic_json(home / 'model-prices.json', [rule])
            reference_costs.refresh(ledger, home, reporting.report_settings(home), {})
            with closing(sqlite3.connect(ledger)) as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM reference_costs').fetchone()[0], 0)
            with closing(core.connect(ledger)) as db, db:
                db.execute('INSERT INTO reference_costs VALUES (?,?,?,?)', ('m', float('inf'), 'test', 'now'))
            payload = dashboard.render(ledger, home / 'report.html')
            self.assertTrue(payload['rows'][0]['cost_missing'])
            core.atomic_json(home / 'model-prices.json', [dict(rule, input=1)])
            reference_costs.refresh(ledger, home, reporting.report_settings(home), {})
            with closing(sqlite3.connect(ledger)) as db:
                self.assertEqual(db.execute('SELECT cost_cny FROM reference_costs').fetchone()[0], 1000)


class StoreInvalidationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.ledger = self.home/'ledger.db'

    def costs(self):
        with closing(sqlite3.connect(self.ledger)) as db:
            return dict(db.execute('SELECT message_id,cost_cny FROM reference_costs'))

    def test_only_actual_usage_updates_invalidate_frozen_costs_in_the_same_transaction(self):
        original = row('a')
        core.store([original, row('b')], self.ledger)
        with closing(core.connect(self.ledger)) as db, db:
            db.execute('CREATE TABLE reference_costs (message_id TEXT PRIMARY KEY, cost_cny REAL NOT NULL, source TEXT NOT NULL, calculated_at TEXT NOT NULL)')
            db.executemany('INSERT INTO reference_costs VALUES (?,?,?,?)',
                           [('a', 1, 'test', 'now'), ('b', 2, 'test', 'now')])
        updated = dict(original, input=2_000_000)
        with closing(core.connect(self.ledger)) as db:
            db.execute('BEGIN')
            core.store([updated, row('b')], self.ledger, connection=db)
            self.assertEqual(dict(db.execute('SELECT message_id,cost_cny FROM reference_costs')), {'b': 2})
            db.rollback()
        self.assertEqual(self.costs(), {'a': 1, 'b': 2})
        core.store([updated, row('b')], self.ledger)
        self.assertEqual(self.costs(), {'b': 2})
        # Replayed or lower cumulative values are not actual updates.
        core.store([original, row('b')], self.ledger)
        self.assertEqual(self.costs(), {'b': 2})
        # A price-rule change may backfill invalidated/missing rows, but must not
        # rewrite the still-frozen historical estimate for b.
        core.atomic_json(self.home/'model-prices.json', [dict(
            provider='p', model='model', effective_from='2026-01-01', input=9,
        )])
        reference_costs.refresh(self.ledger, self.home, reporting.report_settings(self.home), {})
        self.assertEqual(self.costs(), {'a': 18, 'b': 2})


class ReportStagingTests(unittest.TestCase):
    def test_cli_report_stages_active_prices_and_real_migration_markers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root/'workspace'
            home.mkdir()
            remote = root/'remote.db'
            core.store([row()], remote)
            snapshot = root/'input.snapshot.json'
            core.export(remote, 'remote', snapshot)
            rule = dict(provider='p', model='model', effective_from='2026-01-01',
                        currency='CNY', input=3)
            active = root/'shared-prices.json'
            core.atomic_json(active, [rule])
            core.atomic_json(home/'menu-config.json', {'active_price_file': str(active)})
            core.atomic_json(home/'report-settings.json', {
                'timezone_offset': 0, 'usd_to_cny': 7, 'prices': [],
            })
            # Legacy marker locations must be recognized and staged too.
            core.atomic_json(home/'deepseek-price-migration.json', {'completed': True})
            captured = {}

            def render(ledger, dest, **kwargs):
                staged = Path(ledger).parent
                captured['home'] = staged
                captured['settings'] = reporting.report_settings(staged)
                with closing(core.readonly(ledger)) as db:
                    captured['costs'] = dict(db.execute('SELECT message_id,cost_cny FROM reference_costs'))
                return {}

            with patch.object(core, 'DEFAULT_LEDGER', home/'ledger.db'), \
                 patch('pathlib.Path.home', return_value=root), \
                 patch('opencode_usage.dashboard.render', side_effect=render):
                self.assertEqual(core.report([snapshot], root/'report.html'), (1, []))
            effective = captured['settings']
            self.assertEqual(effective['usd_to_cny'], 7)
            self.assertEqual(effective['prices'], [rule])
            self.assertTrue(effective['deepseek_prices_migrated'])
            self.assertEqual(captured['costs'], {'m': 3})
            self.assertFalse(captured['home'].exists())
            self.assertEqual(json.loads(active.read_text(encoding='utf-8')), [rule])
            self.assertFalse((home/'prices').exists())

    def test_cli_report_matches_refreshed_ledger_with_optional_opencode_prices(self):
        def reported_cost(folder):
            with (folder/'reference-costs.csv').open(encoding='utf-8-sig', newline='') as stream:
                record, = csv.DictReader(stream)
            amount = record['参考费用CNY']
            return record['message_id'], float(amount) if amount else None, record['参考费用状态']

        today = datetime(2026, 11, 18, 12, tzinfo=timezone.utc)
        configured = {'p': {'models': {'model': {'cost': {'input': 2}}}}}
        for providers, expected in ((configured, (14, '已知')),
                                    (dict(configured, unrelated=[]), (14, '已知')),
                                    ([], (None, '缺价'))):
            with self.subTest(providers=providers), tempfile.TemporaryDirectory() as tmp, \
                 patch.dict(os.environ, HOME=tmp, USERPROFILE=tmp), \
                 patch.object(dashboard, 'datetime', wraps=datetime) as clock:
                clock.now.return_value = today
                root = Path(tmp)
                home = root/'workspace'
                ledger = home/'ledger.db'
                core.atomic_json(root/'.config/opencode/opencode.json', {'providers': providers})
                core.atomic_json(home/'report-settings.json', {'timezone_offset': 0, 'usd_to_cny': 7})
                core.store([row(created_ms=int(today.timestamp() * 1000))], ledger)
                snapshot = root/'input.snapshot.json'
                core.export(ledger, 'local', snapshot)

                reference_costs.refresh(ledger, home)
                dashboard.render(ledger, home/'report.html', include_csv=True)
                menu_cost = reported_cost(home)
                self.assertEqual(menu_cost, ('m', *expected))
                with patch.object(core, '_default_ledger', return_value=ledger):
                    self.assertEqual(core.report([snapshot], root/'report.html', include_csv=True), (1, []))
                self.assertEqual(reported_cost(root), menu_cost)


class PriceSyncReplaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.local = self.home/'prices/model-prices.json'
        self.local.parent.mkdir()
        self.shared = self.home/'shared.json'
        self.rule = dict(provider='p', model='model', effective_from='2026-01-01', input=3)

    def test_replace_recovers_malformed_local_and_backs_up_exact_bytes(self):
        original = b'\xffnot-json\x00'
        self.local.write_bytes(original)
        remote_bytes = json.dumps([self.rule]).encode('utf-8') + b'\r\n'
        self.shared.write_bytes(remote_bytes)
        self.assertEqual(prices.sync_file(self.home, self.shared, 'replace'), 1)
        self.assertEqual(self.local.read_bytes(), remote_bytes)
        self.assertEqual(json.loads(self.local.read_text(encoding='utf-8')), [self.rule])
        backup, = (self.home/'backups').glob('model-prices-before-sync-*.json')
        self.assertEqual(backup.read_bytes(), original)

    def test_replace_validates_remote_before_touching_bad_local(self):
        original = b'bad local'
        self.local.write_bytes(original)
        self.shared.write_text(json.dumps([dict(self.rule, input=-1)]), encoding='utf-8')
        with self.assertRaises(ValueError):
            prices.sync_file(self.home, self.shared, 'replace')
        self.assertEqual(self.local.read_bytes(), original)
        self.assertFalse((self.home/'backups').exists())

    def test_replace_rechecks_local_concurrency_after_backup(self):
        original = b'bad local'
        self.local.write_bytes(original)
        self.shared.write_text(json.dumps([self.rule]), encoding='utf-8')
        read_local = prices._local_bytes
        calls = []

        def changed(path):
            calls.append(path)
            if len(calls) == 2:
                path.write_bytes(b'concurrent change')
            return read_local(path)

        with patch.object(prices, '_local_bytes', side_effect=changed):
            with self.assertRaisesRegex(ValueError, '发生变化'):
                prices.sync_file(self.home, self.shared, 'replace')
        self.assertEqual(self.local.read_bytes(), b'concurrent change')
        backup, = (self.home/'backups').glob('model-prices-before-sync-*.json')
        self.assertEqual(backup.read_bytes(), original)


class SafetyHardeningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.ledger = self.home/'ledger.db'
        core.store([row()], self.ledger)
        core.atomic_json(self.home/'menu-config.json', {'device_name': 'test'})

    def test_failed_sidecar_publish_removes_partial_backup_files(self):
        real_replace = os.replace

        def fail_json(source, dest):
            if Path(dest).suffix == '.json':
                raise OSError('simulated sidecar failure')
            return real_replace(source, dest)

        with patch('opencode_usage.safety.os.replace', side_effect=fail_json):
            with self.assertRaises(OSError):
                safety.backup(self.home, 'test')
        self.assertEqual(list((self.home/'backups').iterdir()), [])

    def test_symlink_ledger_and_nonregular_backup_entries_are_rejected(self):
        actual = self.home/'actual.db'
        self.ledger.rename(actual)
        self.ledger.symlink_to(actual)
        with self.assertRaises(ValueError):
            safety.backup(self.home, 'test')
        self.ledger.unlink()
        actual.rename(self.ledger)
        folder = self.home/'backups'
        folder.mkdir()
        (folder/'auto-link.db').symlink_to(self.ledger)
        with self.assertRaises(ValueError):
            safety.backups(self.home)
        (folder/'auto-link.db').unlink()
        (folder/'auto-dir.db').mkdir()
        with self.assertRaises(ValueError):
            safety.backups(self.home)

    def test_restore_quarantines_corrupt_current_ledger_without_discarding_it(self):
        selected = safety.backup(self.home, 'test')
        corrupt = b'corrupt ledger bytes'
        self.ledger.write_bytes(corrupt)
        quarantined = safety.restore(self.home, selected)
        self.assertTrue(Path(quarantined).is_file())
        self.assertEqual(Path(quarantined).read_bytes(), corrupt)
        with closing(core.readonly(self.ledger)) as db:
            self.assertEqual(db.execute('SELECT input FROM usage').fetchone()[0], 1_000_000)


class SnapshotBoundsTests(unittest.TestCase):
    def test_malformed_large_numbers_raise_value_error_not_overflow(self):
        cases = [
            ('created_ms', core.MAX_TIMESTAMP_MS + 1),
            ('input', core.SQLITE_MAX_INT + 1),
            ('output', core.SQLITE_MAX_INT + 1),
            ('cost', 10 ** 1000),
            ('cost', float('inf')),
            ('cost', float('nan')),
        ]
        for field, value in cases:
            with self.subTest(field=field, value=value):
                with self.assertRaises(ValueError):
                    core.validate(row(**{field: value}))

    def test_snapshot_session_timestamp_is_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'snapshot.json'
            core.atomic_json(path, {
                'format': 'ocusage-snapshot', 'version': 2, 'device': 'remote',
                'records': [], 'sources': {},
                'sessions': [{'session_id': 's', 'title': None, 'project': None,
                              'time_updated': core.MAX_TIMESTAMP_MS + 1}],
            })
            with self.assertRaisesRegex(ValueError, '会话更新时间'):
                core.read_snapshot(path)

    def test_price_numeric_validation_does_not_leak_overflow(self):
        rule = dict(provider='p', model='model', effective_from='2026-01-01', input=10 ** 1000)
        with self.assertRaises(ValueError):
            reporting.validate(dict(reporting.DEFAULTS, prices=[rule]))
        legacy = dict(provider='reverix', model='model', effective_from='2026-01-01',
                      pricing_type='reverix_legacy', input=1,
                      tiers=[{'condition': '上下文 > 1', 'input': 10 ** 1000}])
        with self.assertRaises(ValueError):
            reporting.validate(dict(reporting.DEFAULTS, prices=[legacy]))


class OpenCodeConfigTests(unittest.TestCase):
    def test_provider_loader_validates_shape_and_overview_falls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root/'.config/opencode/opencode.json'
            config.parent.mkdir(parents=True)
            config.write_text(json.dumps({'providers': {'p': {'models': {'m': {}}}}}), encoding='utf-8')
            with patch('pathlib.Path.home', return_value=root):
                self.assertEqual(reporting.opencode_providers(), {'p': {'models': {'m': {}}}})
                for invalid in ([], {'providers': []}, {'providers': {'p': []}}):
                    config.write_text(json.dumps(invalid), encoding='utf-8')
                    with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                        reporting.opencode_providers()
                home = root/'workspace'
                home.mkdir()
                core.store([row()], home/'ledger.db')
                self.assertIn('model', '\n'.join(prices.overview(home, 'local')))


class ReverixTierTests(unittest.TestCase):
    def test_greatest_matching_context_threshold_wins_in_either_order(self):
        tiers = [
            {'condition': '上下文 > 200,000', 'input': 2},
            {'condition': '上下文 > 100,000', 'input': 4},
            {'condition': '上下文 ≥ 250,000', 'input': 8},
        ]
        sample = row(provider='reverix', input=300_000)
        first = reference_costs.reverix_price(sample, {'models': {'model': {'input': 1, 'tiers': tiers}}})
        second = reference_costs.reverix_price(sample, {'models': {'model': {'input': 1, 'tiers': list(reversed(tiers))}}})
        self.assertAlmostEqual(first, 2.4)
        self.assertEqual(first, second)


class DeepSeekReasoningTests(unittest.TestCase):
    def test_legacy_and_builtin_reasoning_is_missing_instead_of_silently_omitted(self):
        sample = row(provider='deepseek', model='deepseek-flash', reasoning=2,
                     created_ms=int(datetime(2026, 11, 18, 4, tzinfo=timezone.utc).timestamp()*1000))
        builtin = reporting.validate(dict(reporting.DEFAULTS, prices=[]))
        migrated = reporting.validate(dict(reporting.DEFAULTS, prices=deepseek_rules()))
        self.assertTrue(reporting.reference_estimate(sample, {}, builtin)[1])
        self.assertTrue(reporting.reference_estimate(sample, {}, migrated)[1])
        self.assertFalse(reporting.reference_estimate(dict(sample, reasoning=0), {}, builtin)[1])
        explicit = reporting.validate(dict(reporting.DEFAULTS, prices=[dict(
            provider='deepseek', model='deepseek-flash', effective_from='2026-01-01',
            input=1, output=2, reasoning=7,
        )]))
        amount, missing = reporting.reference_estimate(sample, {}, explicit)
        self.assertFalse(missing)
        self.assertAlmostEqual(amount, 1 + 14/1_000_000)

    def test_deepseek_legacy_rejects_negative_peak_reasoning_rate(self):
        rule = deepseek_rules()[0]
        rule['peak'] = dict(rule['peak'], reasoning=-1)
        with self.assertRaisesRegex(ValueError, '推理单价无效'):
            reporting.validate(dict(reporting.DEFAULTS, prices=[rule]))

    def test_reference_refresh_leaves_uncertain_reasoning_rows_retryable(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            ledger = home/'ledger.db'
            sample = row(provider='deepseek', model='deepseek-flash', reasoning=2)
            core.store([sample], ledger)
            settings = reporting.validate(dict(reporting.DEFAULTS, prices=deepseek_rules()))
            reference_costs.refresh(ledger, home, settings, {})
            with closing(sqlite3.connect(ledger)) as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM reference_costs').fetchone()[0], 0)

    def test_cli_report_marks_builtin_deepseek_reasoning_missing(self):
        from opencode_usage import dashboard
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root/'workspace'
            home.mkdir()
            remote = root/'remote.db'
            sample = row(provider='deepseek', model='deepseek-flash', reasoning=2)
            core.store([sample], remote)
            snapshot = root/'input.snapshot.json'
            core.export(remote, 'remote', snapshot)
            captured = {}
            original = dashboard.render

            def render(*args, **kwargs):
                captured['payload'] = original(*args, **kwargs)
                return captured['payload']

            with patch.object(core, 'DEFAULT_LEDGER', home/'ledger.db'), \
                 patch('pathlib.Path.home', return_value=root), \
                 patch.object(dashboard, 'render', side_effect=render):
                core.report([snapshot], root/'report.html')
            self.assertTrue(captured['payload']['rows'][0]['cost_missing'])


if __name__ == '__main__':
    unittest.main()
