import io
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from opencode_usage import core, menu, prices, reference_costs
from opencode_usage.price_migration import convert_opencode, convert_reverix, deepseek_rules


class PriceOverviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.ledger = self.home/'ledger.db'
        isolated = patch.object(Path, 'home', return_value=self.home)
        isolated.start()
        self.addCleanup(isolated.stop)

    def row(self, mid, provider, model, cost=0):
        return dict(zip(core.FIELDS, (mid, 'session', 1794960000000, provider, model, 100, 20, 0, 5, 0, cost)))

    def checked_overview(self, row, rules, expected_cny, **settings):
        """Compare the price view (before and after a freeze) to the actual charge."""
        home = self.home/row['message_id']
        ledger = home/'ledger.db'
        core.store([row], ledger)
        core.atomic_json(home/'model-prices.json', rules)
        core.atomic_json(home/'report-settings.json', dict({'usd_to_cny': 7}, **settings))
        text = '\n'.join(prices.overview(home, 'local'))
        reference_costs.refresh(ledger, home)
        with closing(core.readonly(ledger)) as db:
            frozen = db.execute('SELECT cost_cny FROM reference_costs').fetchone()
        if expected_cny is None:
            self.assertIsNone(frozen)
            self.assertIn('缺价 1 条', text)
        else:
            self.assertIsNotNone(frozen)
            self.assertAlmostEqual(frozen[0], expected_cny, delta=1e-12)
            self.assertNotIn('缺价 1 条', text)
        self.assertEqual(text, '\n'.join(prices.overview(home, 'local')))
        return text

    def test_empty_and_recorded_models(self):
        self.assertIn('暂无台账', '\n'.join(prices.overview(self.home, 'local')))
        rows = [self.row('a', 'deepkey', 'gpt-6-luna'), self.row('b', 'unknown', 'missing'), self.row('c', 'intern', 'free'), self.row('d', 'remote', 'other'), self.row('e', 'unattributed', 'other')]
        sources = {mid: [{'id': 'local', 'name': '本机'}] for mid in ('a', 'b', 'c')}
        sources['d'] = [{'id': 'remote', 'name': '远端'}]
        core.store(rows, self.ledger, sources)
        core.atomic_json(self.home/'report-settings.json', {'usd_to_cny': 7})
        core.atomic_json(self.home/'model-prices.json', [dict(provider='deepkey', model='gpt-6-luna', effective_from='2026-01-01', currency='USD', input=0.1, output=0.5, cache_read=0.01)])
        text = '\n'.join(prices.overview(self.home, 'local'))
        self.assertIn('1.1  gpt-6-luna', text)
        self.assertIn('人民币元 / 百万 Token', text)
        self.assertIn('输入 ¥0.7000', text)
        self.assertIn('remote', text)
        self.assertIn('unattributed', text)
        self.assertIn('intern', text)
        self.assertIn('免费渠道', text)
        self.assertIn('missing', text)
        self.assertIn('缺价 1 条', text)

    def test_latest_empty_message_does_not_hide_live_tier(self):
        now = datetime.fromisoformat('2026-12-29T22:26:11+08:00')
        model = 'gpt-6.3-astra-fast'
        costs = [{'input': 8, 'output': 40},
                 {'input': 16, 'output': 60, 'tier': {'type': 'context', 'size': 272000}}]
        core.atomic_json(self.home/'.config/opencode/opencode.json',
                         {'providers': {'openai': {'models': {model: {'cost': costs}}}}})
        core.atomic_json(self.home/'report-settings.json', {'usd_to_cny': 7, 'timezone_offset': 8})
        used = dict(self.row('used', 'openai', model), created_ms=int(now.timestamp()*1000),
                    input=272001, cache_read=0)
        empty = dict(used, message_id='empty', created_ms=used['created_ms']+1000, input=0, output=0)
        core.store([dict(used, message_id='older', created_ms=used['created_ms']-1000, input=10),
                    used, dict(empty, message_id='charge', cost=1), empty], self.ledger)
        with patch('opencode_usage.dashboard.datetime', wraps=datetime) as clock:
            clock.now.return_value = now
            sample, = prices.latest_prices(self.home)
            text = '\n'.join(prices.overview(self.home, 'local'))
        self.assertTrue(sample['live'])
        self.assertEqual(sample['source'], '~/.config/opencode/opencode.json')
        self.assertEqual(sample['tier'], '上下文 > 272,000')
        self.assertIn('输入 ¥112.0000', sample['rates'])
        self.assertIn(sample['rates'], text)
        self.assertIn('22:26:11', text)

    def test_price_sample_fallback_without_token_usage(self):
        empty = dict(self.row('empty', 'p', 'only-empty'), **dict.fromkeys(core.COUNTS, 0))
        core.store([empty, dict(empty, message_id='new', model='fee'),
                    dict(empty, message_id='old', model='fee', cost=1, created_ms=0)], self.ledger)
        fee, blank = prices.latest_prices(self.home)
        self.assertEqual(fee['source'], '消息原始费用')
        self.assertEqual(blank['source'], '无计费用量')
        text = '\n'.join(prices.overview(self.home, 'local'))
        self.assertIn('无 Token 明细', text)
        self.assertIn('无 Token 用量或原始费用', text)

    def test_live_and_migrated_opencode_tiers_and_real_fallback(self):
        config = {'reverix': {'models': {'model': {'cost': [
            {'input': 1, 'output': 2, 'cache': {'read': .1}},
            {'tier': {'type': 'context', 'size': 1000}, 'input': 2, 'output': 4},
        ]}}}}
        converted = convert_opencode(config, '2026-01-01')
        now = datetime.fromisoformat('2026-11-18T10:00:00+08:00')
        row = dict(self.row('base', 'reverix', 'model'), created_ms=int(now.timestamp()*1000),
                   input=995, cache_read=5, output=1, reasoning=2)
        with patch('opencode_usage.dashboard.datetime', wraps=datetime) as clock:
            clock.now.return_value = now
            text = self.checked_overview(row, converted, (995 + 5*.1 + 3*2)*7/1e6)
            self.assertIn('上下文 1,000 · 基础价', text)
            self.assertIn('输出/推理 ¥14.0000', text)
            long_context = dict(row, message_id='long', input=1001, cache_read=0)
            text = self.checked_overview(long_context, converted, (1001*2+3*4)*7/1e6)
            self.assertIn('上下文 > 1,000', text)
            self.assertIn('输入 ¥14.0000  ·  输出/推理 ¥28.0000', text)
            # A migrated tier replaces, rather than inherits, the base cache rate.
            above = dict(row, message_id='above', input=996, cost=5)
            text = self.checked_overview(above, converted, None)
            self.assertIn('上下文 > 1,000 · 本条缺缓存读单价', text)
            self.assertIn('输入 ¥14.0000', text)
            self.assertIn('缓存读 —', text)
            self.assertNotIn('使用原始费用', text)
            # The same partial LIVE tier falls through to the workspace instead.
            # A malformed unrelated entry is not the price source for this row.
            core.atomic_json(self.home/'.config/opencode/opencode.json', {'providers': dict(config, unrelated=[])})
            fixed = [dict(provider='reverix', model='model', effective_from='2026-01-01',
                          input=9, output=3, reasoning=5, cache_read=0)]
            text = self.checked_overview(dict(above, message_id='fallback'), fixed, (996*9+3+2*5)/1e6)
            self.assertIn('固定价', text)
            self.assertIn('推理 ¥5.0000', text)
            self.assertIn('缓存读 ¥0.0000', text)
            self.assertNotIn('opencode.json', text)
            valid = dict(long_context, message_id='live')
            text = self.checked_overview(valid, fixed, (1001*2+3*4)*7/1e6)
            self.assertIn('上下文 > 1,000', text)
            self.assertIn('输出/推理 ¥28.0000', text)
            self.assertIn('opencode.json', text)
            # No live config for a historical message, even from Reverix.
            historical = dict(valid, message_id='old', created_ms=0, cost=.2)
            text = self.checked_overview(historical, [], 1.4)
            self.assertIn('使用原始费用（USD）', text)
            self.assertNotIn('opencode.json', text)

    def test_data_menu_opens_prices_without_refresh(self):
        with patch('opencode_usage.menu.prompt', side_effect=['5', '', '0']), patch.object(menu, 'refresh') as refresh, patch('sys.stdout', io.StringIO()) as output:
            menu.data_menu(self.home, {}, 'test')
        self.assertIn('[5] 模型参考价格', output.getvalue())
        self.assertIn('暂无台账', output.getvalue())
        self.assertIn('github.com/Deal23/opencode-usage/blob/main/docs/AI-PRICE-GUIDE.md', output.getvalue())
        self.assertIn('本工具不会自动调用 AI', output.getvalue())
        refresh.assert_not_called()

    def test_report_preferences_has_no_ai_update_entry(self):
        with patch('opencode_usage.menu.prompt', return_value='0'), patch('sys.stdout', io.StringIO()) as output:
            menu.report_preferences(self.home)
        self.assertNotIn('AI 检索', output.getvalue())

    def test_reverix_site_prices_apply_to_recorded_cost_and_include_sources(self):
        rows = [self.row('a', 'reverix', 'gpt-6.1-sol', 1), self.row('b', 'reverix', 'grok-4.7', 1), self.row('c', 'reverix', 'claude-opus-4-6', 1)]
        rows[0]['input'] = 272000  # + 5 cache-read tokens crosses the strict boundary
        rows[1]['input'] = 199995
        core.store(rows, self.ledger, {r['message_id']: [{'id': 'local', 'name': '本机'}] for r in rows})
        core.atomic_json(self.home/'reverix-prices.json', {'source': 'https://tipc.reverix.ai/pricing', 'retrieved': '2026-11-17', 'models': {'gpt-6.1-sol': {'input': 0.7, 'output': 3.5, 'tiers': [{'condition': '上下文 > 272,000', 'input': 1.4}]}, 'grok-4.7': {'input': 0.3, 'tiers': [{'condition': '上下文 ≥ 200,000', 'input': 0.6}]}}})
        text = '\n'.join(prices.overview(self.home, 'local'))
        self.assertIn('输入 ¥1.4000', text)
        self.assertIn('上下文 > 272,000', text)
        self.assertIn('上下文 ≥ 200,000', text)
        self.assertIn('输入 ¥0.6000', text)
        self.assertIn('claude-opus-4-6', text)
        self.assertIn('无适用单价 · 使用原始费用', text)
        self.assertIn('── 1. reverix ─', text)
        self.assertIn('参考来源：', text)
        self.assertIn('https://tipc.reverix.ai/pricing', text)
        self.assertIn('消息原始费用', text)
        self.assertEqual(text.count('https://tipc.reverix.ai/pricing'), 1)
        # Unlike a missing rule, a partial site tariff cannot fall back to the recorded fee.
        self.assertEqual(text.count('缺价 1 条'), 2)

    def test_shared_reverix_overview_uses_same_sample_but_preserves_channels(self):
        now = datetime.fromisoformat('2026-12-29T12:00:00+08:00')
        current = dict(self.row('new', 'reverix', 'm'), created_ms=int(now.timestamp()*1000))
        past = dict(self.row('old', 'reverix_sdu', 'm'), created_ms=0, cost=1)
        core.store([current, past], self.ledger)
        core.atomic_json(self.home/'.config/opencode/opencode.json', {'providers': {
            'reverix': {'models': {'m': {'cost': {'input': 1, 'output': 2, 'cache': {'read': .1}}}}}}})
        with patch('opencode_usage.dashboard.datetime', wraps=datetime) as clock:
            clock.now.return_value = now
            primary, alias = prices.latest_prices(self.home)
            text = '\n'.join(prices.overview(self.home, 'local'))
        self.assertEqual(primary['provider'], 'reverix')
        self.assertEqual(alias['provider'], 'reverix_sdu')
        self.assertEqual(alias['sample_provider'], 'reverix')
        self.assertTrue(primary['live'])
        self.assertEqual(primary['rates'], alias['rates'])
        self.assertEqual(text.count(primary['rates']), 2)
        self.assertIn('共用 reverix', text)
        self.assertNotIn('当天及以后', text)

    def test_migrated_deepseek_peak_boundaries_and_window_fallback(self):
        row = dict(self.row('ds', 'deepseek', 'deepseek-flash'), input=1_000_000, output=0, cache_read=0)
        rules = deepseek_rules()
        for i, (stamp, tier, rate) in enumerate([
            ('2026-09-24 23:59:59.999', '峰时价', 2),
            ('2026-09-25 10:00:00', '谷时价', 1),  # holiday, despite weekday peak hours
            ('2026-11-18 08:59:59.999', '谷时价', 1), ('2026-11-18 09:00:00', '峰时价', 2),
            ('2026-11-18 10:00:00', '峰时价', 2), ('2026-11-18 12:00:00', '谷时价', 1),
            ('2026-11-18 14:00:00', '峰时价', 2), ('2026-11-18 18:00:00', '谷时价', 1),
            ('2026-11-21 10:00:00', '谷时价', 1), ('2026-12-31 23:59:59', '谷时价', 1),
            ('2027-01-01 00:00:00', '峰时价', 2),
        ]):
            with self.subTest(stamp=stamp):
                moment = datetime.fromisoformat(stamp + '+08:00')
                sample = dict(row, message_id=f'ds{i}', created_ms=round(moment.timestamp()*1000))
                text = self.checked_overview(sample, rules, rate)
                self.assertIn(f'  {stamp}+08:00 · 上下文 1,000,000 · {tier}', text.splitlines())
                self.assertEqual(prices.latest_prices(self.home/sample['message_id'])[0]['tier'], tier)
                self.assertIn(f'输入 ¥{rate:.4f}', text)
                self.assertIn(f'输出 ¥{4*rate:.4f}', text)
                self.assertIn(f'缓存读 ¥{.02*rate:.4f}', text)
                self.assertNotIn(f'输入 ¥{3-rate:.4f}', text)
                self.assertIn('推理 —', text)

    def test_deepseek_legacy_can_explicitly_price_reasoning_peak_and_offpeak(self):
        base = deepseek_rules()[0]
        rule = dict(base, effective_from='2026-12-23', reasoning=4,
                    peak={**base['peak'], 'reasoning': 8}, source='test')
        for stamp, expected, label in (
            ('2026-12-23 10:00:00', (100*2 + 5*.04 + 20*8 + 3*8) / 1e6, '峰时价'),
            ('2026-12-23 12:00:00', (100 + 5*.02 + 20*4 + 3*4) / 1e6, '谷时价'),
        ):
            with self.subTest(stamp=stamp):
                moment = datetime.fromisoformat(stamp + '+08:00')
                row = dict(self.row('peak' if label == '峰时价' else 'off', 'deepseek', 'deepseek-flash'),
                           created_ms=int(moment.timestamp()*1000), reasoning=3, cost=1)
                text = self.checked_overview(row, [rule], expected)
                self.assertIn(label, text)
                self.assertIn('推理 ¥8.0000' if label == '峰时价' else '推理 ¥4.0000', text)
                self.assertNotIn('本条缺推理单价', text)
        partial = dict(base, effective_from='2026-12-23')
        row = dict(self.row('missing', 'deepseek', 'deepseek-flash'), reasoning=3)
        text = self.checked_overview(row, [partial], None)
        self.assertIn('本条缺推理单价', text)

    def test_deepseek_unpriced_reasoning_cache_write_and_charge_only(self):
        rules = deepseek_rules()
        row = dict(self.row('reason', 'deepseek', 'deepseek-flash', cost=1), reasoning=1)
        text = self.checked_overview(row, rules, None)
        self.assertIn('本条缺推理单价', text)
        self.assertNotIn('输出/推理', text)
        for mid, overrides, amount, label in [
            ('write', {'cache_write': 1}, 7, '使用原始费用（USD）'),
            ('unknown', {'cache_write': 1, 'cost': 0}, None, '缺价 · 无适用单价'),
            ('fee', dict.fromkeys(core.COUNTS, 0), 7, '无 Token 明细'),
        ]:
            with self.subTest(mid=mid):
                text = self.checked_overview(dict(row, message_id=mid, **overrides), rules, amount)
                self.assertIn(label, text)
                self.assertNotIn('输入 ¥', text)
                self.assertNotIn('免费渠道', text)
        text = self.checked_overview(dict(row, message_id='free'), rules, 0, free_providers=['deepseek'])
        self.assertIn('免费渠道 · ¥0', text)
        self.assertNotIn('输入 ¥', text)

    def test_migrated_reverix_boundaries_peak_overrides_and_inheritance(self):
        rules = convert_reverix({'source': 'fixture', 'models': {'model': {
            'input': 1, 'output': 2, 'cache_read': .1, 'cache_write': .2, 'tiers': [
                {'condition': '工作日高峰（北京时间 09:00–12:00、14:00–18:00）', 'input': 7},
                {'condition': '上下文 ≥ 200', 'input': 3, 'output': 8},
                {'condition': '上下文 > 100', 'input': 2, 'cache_read': .4}]}}})
        for i, (context, stamp, tier, inp, out, read) in enumerate([
            (100, '11-18 12', '基础价', 1, 2, .1), (101, '11-18 12', '上下文 > 100', 2, 2, .4),
            (200, '11-18 12', '上下文 ≥ 200', 3, 8, .1), (200, '11-18 10', '上下文 ≥ 200 + 工作日高峰', 7, 8, .1),
            # Reverix uses weekdays, not DeepSeek's holiday calendar.
            (100, '09-25 10', '工作日高峰', 7, 2, .1),
        ]):
            with self.subTest(context=context, stamp=stamp):
                moment = datetime.fromisoformat(f'2026-{stamp}:00:00+08:00')
                row = dict(self.row(f'rev{i}', 'reverix', 'model'), created_ms=int(moment.timestamp()*1000),
                           input=context-10, cache_read=6, cache_write=4, output=3, reasoning=2)
                charge = ((context-10)*inp + 5*out + 6*read + 4*.2)/1e6
                # Rule effective dates use the report timezone; peak hours do not.
                text = self.checked_overview(row, rules, charge, timezone_offset=-8)
                self.assertIn(f'上下文 {context} · {tier}', text)
                self.assertIn(f'输入 ¥{inp:.4f}  ·  输出/推理 ¥{out:.4f}', text)
                self.assertIn(f'缓存读 ¥{read:.4f}  ·  缓存写 ¥0.2000', text)

    def test_latest_message_with_current_tariff_does_not_reprice_frozen_rows(self):
        rules = deepseek_rules()
        path = self.home/'model-prices.json'
        core.atomic_json(path, rules)
        latest = dict(self.row('latest', 'deepseek', 'deepseek-flash'), input=1_000_000,
                      created_ms=int(datetime.fromisoformat('2026-11-18T10:00:00+08:00').timestamp()*1000),
                      output=0, cache_read=0)
        earlier = dict(latest, message_id='older', created_ms=latest['created_ms']-2*3_600_000, input=2_000_000)
        core.store([latest, earlier], self.ledger)
        reference_costs.refresh(self.ledger, self.home)
        with closing(core.readonly(self.ledger)) as db:
            before = db.execute('SELECT * FROM reference_costs ORDER BY message_id').fetchall()
        self.assertEqual(before[0][0:2], ('latest', 2))
        rules[0]['peak']['input'] = 9
        core.atomic_json(path, rules)
        with patch('opencode_usage.prices.pending_estimate', side_effect=AssertionError('frozen message repriced')):
            text = '\n'.join(prices.overview(self.home, 'local'))
        self.assertIn('10:00:00+08:00 · 上下文 1,000,000 · 峰时价', text)
        self.assertIn('输入 ¥9.0000', text)
        self.assertNotIn('谷时价', text)
        self.assertIn('不重算已保存费用', text)
        with closing(core.readonly(self.ledger)) as db:
            self.assertEqual(before, db.execute('SELECT * FROM reference_costs ORDER BY message_id').fetchall())

    def test_supplier_dividers_fill_width(self):
        from opencode_usage.textboard import cell_width
        rows = [self.row('a', 'deepkey', 'gpt-6-luna'), self.row('b', 'intern', 'free')]
        core.store(rows, self.ledger, {r['message_id']: [{'id': 'local', 'name': '本机'}] for r in rows})
        lines = prices.overview(self.home, 'local', width=60)
        headings = [line for line in lines if line.startswith('── ')]
        self.assertEqual(len(headings), 2)
        self.assertTrue(all(cell_width(line) == 60 for line in headings))

    def test_models_rank_by_usage_and_include_unattributed(self):
        low = self.row('a', 'deepkey', 'gpt-5.6-luna')
        high = self.row('b', 'deepkey', 'gpt-6-luna')
        high['input'] = 10000
        other = self.row('c', 'remote', 'other')
        core.store([low, high, other], self.ledger, {'a': [{'id': 'local', 'name': '本机'}], 'c': [{'id': 'remote', 'name': '远端'}]})
        text = '\n'.join(prices.overview(self.home, 'local'))
        self.assertIn('1.1  gpt-6-luna', text)
        self.assertIn('1.2  gpt-5.6-luna', text)
        self.assertIn('remote', text)


if __name__ == '__main__':
    unittest.main()
