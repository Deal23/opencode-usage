import csv
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch
from datetime import datetime, timezone
from pathlib import Path

from opencode_usage import core, reference_costs, reporting


class ReferenceCostsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.ledger = self.home / 'ledger.db'
        isolated_home = patch.object(Path, 'home', return_value=self.home)
        isolated_home.start()
        self.addCleanup(isolated_home.stop)

    def row(self, mid, model='model', hour=2):
        stamp = int(datetime(2026, 11, 18, hour, tzinfo=timezone.utc).timestamp() * 1000)
        return dict(zip(core.FIELDS, (mid, 'session', stamp, 'reverix', model, 1000000, 0, 0, 0, 0, 0)))

    def snapshot(self, models):
        core.atomic_json(self.home / 'reverix-prices.json', {'models': models})

    def run_refresh(self):
        reference_costs.refresh(self.ledger, self.home, reporting.report_settings(self.home), {})

    def costs(self):
        with closing(sqlite3.connect(self.ledger)) as db:
            return dict(db.execute('SELECT message_id,cost_cny FROM reference_costs'))

    def test_freeze_and_retry_missing(self):
        core.store([self.row('priced'), self.row('missing', 'later')], self.ledger)
        self.snapshot({'model': {'input': 1}})
        self.run_refresh()
        self.assertEqual(self.costs(), {'priced': 1})
        self.snapshot({'model': {'input': 9}, 'later': {'input': 2}})
        self.run_refresh()
        self.assertEqual(self.costs(), {'priced': 1, 'missing': 2})

    def test_import_refresh_loads_workspace_pricing_unless_inputs_are_explicit(self):
        used = dict(self.row('configured'), created_ms=int(datetime.now(timezone.utc).timestamp() * 1000) + 86_400_000, cost=1)
        core.store([used], self.ledger)
        core.atomic_json(self.home/'report-settings.json', {'usd_to_cny': 7})
        core.atomic_json(self.home/'.config/opencode/opencode.json', {
            'providers': {'reverix': {'models': {'model': {'cost': {'input': 2}}}}},
        })
        reference_costs.refresh(self.ledger, self.home)
        self.assertEqual(self.costs(), {'configured': 14})
        core.store([dict(used, message_id='explicit')], self.ledger)
        reference_costs.refresh(self.ledger, self.home, dict(reporting.report_settings(self.home), usd_to_cny=5), {})
        self.assertEqual(self.costs(), {'configured': 14, 'explicit': 5})

    def test_charge_only_messages_freeze_and_reconcile_without_token_activity(self):
        from opencode_usage import dashboard
        used = self.row('used')
        fee = dict(used, message_id='fee', input=0, cost=2)
        solo = dict(fee, message_id='solo', session_id='solo', model='fee-only',
                    created_ms=used['created_ms'] - 86_400_000, cost=3)
        idle = dict(solo, message_id='idle', session_id='idle', model='idle', cost=0)
        core.store([fee, used, solo, idle], self.ledger)
        self.snapshot({'model': {'input': 3}})
        core.atomic_json(self.home/'model-prices.json', [dict(
            provider='reverix', model='fee-only', effective_from='2026-01-01', input=9)])
        core.atomic_json(self.home/'report-settings.json', {'usd_to_cny': 7})
        self.run_refresh()
        frozen = {'used': 3, 'fee': 14, 'solo': 21}
        self.assertEqual(self.costs(), frozen)
        core.atomic_json(self.home/'report-settings.json', {'usd_to_cny': 9})
        self.run_refresh()
        self.assertEqual(self.costs(), frozen)

        page = self.home/'report.html'
        data = dashboard.render(self.ledger, page, include_csv=True)
        self.assertEqual({r['message_id']: r['cost'] for r in data['rows']}, dict(frozen, idle=0))
        with page.with_name('reference-costs.csv').open(encoding='utf-8-sig', newline='') as stream:
            amounts = {r['message_id']: (float(r['原费用USD']), float(r['参考费用CNY']), r['参考费用状态'])
                       for r in csv.DictReader(stream)}
        self.assertEqual(amounts, {'used': (0, 3, '已知'), 'fee': (2, 14, '已知'),
                                   'solo': (3, 21, '已知'), 'idle': (0, 0, '已知')})
        self.assertEqual({m['model']: (m['messages'], m['cost']) for m in data['models']},
                         {'model': (1, 17), 'fee-only': (0, 21)})
        self.assertEqual({s['id']: (s['messages'], s['cost']) for s in data['sessions']},
                         {'session': (2, 17), 'solo': (1, 21)})
        self.assertEqual([(d['total'], d['cost']) for d in data['daily']], [(0, 21), (1000000, 17)])
        self.assertIn('| 全部 | 2026-11-17 | 2026-11-18 | 1,000,000 | ¥38.0000 |', page.with_suffix('.md').read_text(encoding='utf-8'))
        self.assertIn('统计区间  2026-11-17 — 2026-11-18', page.with_suffix('.txt').read_text(encoding='utf-8'))
        self.assertEqual(data['days'], ['2026-11-18'])
        self.assertEqual([h['date'] for h in data['activity_hours']], data['days'])
        html = page.read_text(encoding='utf-8')
        self.assertIn('<div class="k-value">¥38.00</div>', html)
        self.assertIn('1 个活跃日', html)

    def test_peak_and_boundary(self):
        price = {'input': 0.5, 'tiers': [{'condition': '工作日高峰', 'input': 1}]}
        self.assertEqual(reference_costs.reverix_price(self.row('peak', hour=2), {'models': {'model': price}}), 1)
        self.assertEqual(reference_costs.reverix_price(self.row('off', hour=4), {'models': {'model': price}}), 0.5)
        price = {'input': 1, 'tiers': [{'condition': '上下文 ≥ 200,000', 'input': 2}]}
        row = self.row('boundary')
        row['input'] = 200000
        self.assertAlmostEqual(reference_costs.reverix_price(row, {'models': {'model': price}}), 0.4)

    def test_null_unused_rates_are_allowed(self):
        price = {'input': 1, 'output': None, 'cache_read': None, 'cache_write': None}
        self.assertEqual(reference_costs.reverix_price(self.row('input-only'), {'models': {'model': price}}), 1)
        row = self.row('uses-output')
        row['output'] = 1
        self.assertIsNone(reference_costs.reverix_price(row, {'models': {'model': price}}))
        malformed = dict(price, output='bad')
        self.assertIsNone(reference_costs.reverix_price(self.row('input-only'), {'models': {'model': malformed}}))

    def test_partial_price_is_not_frozen(self):
        row = self.row('partial')
        row['cache_write'] = 1
        core.store([row], self.ledger)
        self.snapshot({'model': {'input': 1}})
        self.run_refresh()
        self.assertEqual(self.costs(), {})

    def test_current_config_precedes_legacy_snapshot(self):
        row = self.row('today')
        row['created_ms'] = int(datetime.now(timezone.utc).timestamp()*1000)
        core.store([row], self.ledger)
        self.snapshot({'model': {'input': 1}})
        settings = reporting.report_settings(self.home)
        providers = {'reverix': {'models': {'model': {'cost': {'input': 2}}}}}
        reference_costs.refresh(self.ledger, self.home, settings, providers)
        self.assertAlmostEqual(self.costs()['today'], 2 * settings['usd_to_cny'])

    def test_report_uses_frozen_value_after_price_changes(self):
        from opencode_usage import dashboard
        core.store([self.row('priced')], self.ledger)
        self.snapshot({'model': {'input': 1}})
        self.run_refresh()
        self.snapshot({'model': {'input': 9}})
        payload = dashboard.render(self.ledger, self.home / 'report.html')
        self.assertEqual(payload['rows'][0]['cost'], 1)
        self.assertFalse(payload['rows'][0]['cost_missing'])

    def test_manual_price_preview_and_backfill(self):
        from opencode_usage import prices
        core.store([self.row('missing')], self.ledger)
        self.run_refresh()
        group = prices.missing_models(self.home)[0]
        self.assertEqual((group['messages'], group['tokens']), (1, 1000000))
        rule = dict(provider='reverix', model='model', effective_from='2026-11-18', currency='CNY', input=2)
        self.assertEqual(prices.preview_rule(self.home, rule), 1)
        prices.save_rule(self.home, rule)
        self.run_refresh()
        self.assertEqual(self.costs(), {'missing': 2})
        self.assertEqual(prices.missing_models(self.home), [])
        with self.assertRaises(ValueError):
            prices.save_rule(self.home, rule)

    def test_incomplete_manual_rule_is_not_free(self):
        from opencode_usage import prices
        row = self.row('missing')
        row['cache_write'] = 20
        core.store([row], self.ledger)
        self.run_refresh()
        rule = dict(provider='reverix', model='model', effective_from='2026-11-18', currency='CNY', input=2)
        self.assertEqual(prices.preview_rule(self.home, rule), 0)
        prices.save_rule(self.home, rule)
        self.run_refresh()
        self.assertEqual(self.costs(), {})

    def test_interactive_entry_saves_and_backfills(self):
        from opencode_usage import menu, prices
        core.store([self.row('missing')], self.ledger)
        self.run_refresh()
        with patch.object(menu, 'prompt', side_effect=['1', '1', '', '2', '', '', '', '', '', '', 'y']), patch.object(menu, 'show_report', return_value={}), patch.object(menu, 'notice'):
            menu.price_entry(self.home, 'device')
        self.assertEqual(self.costs(), {'missing': 2})
        self.assertEqual(prices.missing_models(self.home), [])

    def test_cancel_does_not_write_price(self):
        from opencode_usage import menu
        core.store([self.row('missing')], self.ledger)
        self.run_refresh()
        with patch.object(menu, 'prompt', side_effect=['1', '1', '', '2', '', '', '', '', '', '', 'n']), patch.object(menu, 'notice'):
            menu.price_entry(self.home, 'device')
        self.assertFalse((self.home / 'prices' / 'model-prices.json').exists())
        self.assertEqual(self.costs(), {})


if __name__ == '__main__':
    unittest.main()
