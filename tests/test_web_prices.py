from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from opencode_usage import core, reference_costs, safety
from opencode_usage.price_migration import deepseek_rules
from opencode_usage.web_actions import settings_from_browser


class WebPriceTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.context = SimpleNamespace(home=self.home, config={}, device='local',
                                       operation_lock=Lock(), restart_required=Event())
        self.ledger = self.home/'ledger.db'
        self.path = self.home/'prices/model-prices.json'
        for mock in (patch.object(Path, 'home', return_value=self.home),
                     patch('opencode_usage.actions.show_report', return_value={})):
            mock.start()
            self.addCleanup(mock.stop)
        core.atomic_json(self.home/'report-settings.json', {'usd_to_cny': 7})
        self.fixed = dict(provider='p', model='m', effective_from='1970-01-01', currency='CNY',
                          input=2, cache_read=0, note='preserve me')
        self.other = dict(self.fixed, effective_from='1970-01-02', input=10)
        core.atomic_json(self.path, [self.fixed, self.other, deepseek_rules()[0]])
        self.original = self.path.read_bytes()
        row = dict(zip(core.FIELDS, ('a', 's', 1000, 'p', 'm', 1000000, 0, 0, 0, 0, 1)))
        core.store([row, dict(row, message_id='b'), dict(row, message_id='late', created_ms=86400000),
                    dict(row, message_id='missing', output=1, cost=0),
                    dict(row, message_id='other', provider='q')], self.ledger)
        reference_costs.refresh(self.ledger, self.home)
        self.rates = dict(provider='p', model='m', currency='USD', input=3)

    def call(self, action, **data):
        return settings_from_browser(self.context, 'prices-'+action, data)

    def costs(self):
        with closing(core.readonly(self.ledger)) as db:
            return dict(db.execute('SELECT message_id,cost_cny FROM reference_costs'))

    def override(self, **args):
        preview=self.call('override-preview', **args)
        self.call('override-save', confirm=True, digest=preview['digest'], **args)
        return preview

    def test_locks_follow_usage_and_auto_unlock_uses_current_prices(self):
        self.override(rule=self.rates, ids=['a'])
        self.override(rule={}, ids=['b'], mode='total', amount=9)
        core.atomic_json(self.home/'report-settings.json', {'usd_to_cny':8})
        row = dict(zip(core.FIELDS, ('a','s',1001,'p','m',1000000,0,0,0,0,1)))
        for tokens in (1000000,2000000):
            core.store([dict(row, message_id=mid,input=tokens) for mid in ('a','b')],self.ledger)
            reference_costs.refresh(self.ledger,self.home)
            self.assertEqual(self.costs()['a'],21*tokens/1e6)
            self.assertEqual(self.costs()['b'],9)
        self.override(rule={}, ids=['a','b'], mode='auto')
        self.assertEqual((self.costs()['a'],self.costs()['b']),(4,4))
        self.call('undo',id=self.call('history')[0]['id'],confirm=True)
        self.assertEqual((self.costs()['a'],self.costs()['b']),(42,9))

    def test_scoped_bulk_across_pages_protects_locks_and_undo_retains_new_rows(self):
        rows=[dict(zip(core.FIELDS,(f'new{i}','sid',3000,'p','m',1000000,0,0,0,0,0))) for i in range(140)]
        core.store(rows,self.ledger,{r['message_id']:[dict(id='d',name='D')] for r in rows})
        with closing(core.connect(self.ledger)) as db,db:
            core.metadata_schema(db)
            core.merge_metadata(db,'sid','Sample','/project',100)
        self.override(rule={},ids=['new1'],mode='total',amount=6)
        scope=dict(start='1970-01-01',end='1970-01-01',device='d',project='/project',session='sid')
        preview=self.override(rule=self.rates,filters=scope)
        self.assertEqual((preview['matched'],preview['count'],preview['locked'],preview['skipped']),(140,139,1,1))
        self.assertEqual(preview['after'],139*21)
        self.assertEqual(self.costs()['new1'],6)
        event=self.call('history')[0]
        core.store([dict(rows[0],message_id='unrelated')],self.ledger)
        self.call('undo',id=event['id'],confirm=True)
        self.assertNotIn('new2',self.costs())
        self.assertEqual(self.costs()['new1'],6)
        with closing(core.readonly(self.ledger)) as db:
            self.assertEqual(db.execute('select count(*) from usage').fetchone(),(146,))

    def test_cancel_rollback_and_stale_undo(self):
        from opencode_usage.pricing import overrides
        preview=self.call('override-preview',rule=self.rates,ids=['a','b'])
        def cancel(stage,n):
            if stage=='提交费用':
                raise ValueError('cancel')
        with self.assertRaisesRegex(ValueError,'cancel'):
            overrides.run(self.home,self.rates,['a','b'],save=True,digest=preview['digest'],progress=cancel)
        self.assertEqual(self.costs()['a'],2)
        self.override(rule=self.rates,ids=['a'])
        event=self.call('history')[0]
        self.override(rule={},mode='total',amount=5,ids=['a'])
        with self.assertRaisesRegex(ValueError,'已更新'):
            self.call('undo',id=event['id'],confirm=True)
        self.assertEqual(self.costs()['a'],5)

    def test_tiers_multiplier_historical_and_locked_fx(self):
        core.atomic_json(self.home/'report-settings.json', {'usd_to_cny':7,'fx_history':{'1970-01-02':8}})
        rule=dict(self.rates, multiplier=.5,context_rates=[dict(above=999999,input=5)])
        self.override(rule=rule,ids=['a','late'])
        self.assertEqual((self.costs()['a'],self.costs()['late']),(17.5,20))
        self.override(rule=dict(rule,fixed_fx=2),ids=['late'])
        self.assertEqual(self.costs()['late'],5)

    def test_rule_batch_round_trip_and_revert(self):
        from opencode_usage.pricing import rules
        view=self.call('get')
        self.assertEqual(rules.parse(self.call('export')['csv']),view['rules'])
        payload=dict(version=view['version'],indices=[0,1],multiplier=.5)
        preview=self.call('batch-preview',**payload)
        with self.assertRaises(ValueError):
            self.call('batch-save',**payload,confirm=True,digest=preview['digest'])
        self.call('batch-save',**payload,overwrite=True,confirm=True,digest=preview['digest'])
        self.assertEqual(self.call('get')['rules'][0]['multiplier'],.5)
        self.call('undo',id=self.call('history')[0]['id'],confirm=True)
        self.assertEqual(self.call('get')['rules'],view['rules'])

    def test_remove_rules_then_restore_positions(self):
        view = self.call('get')
        payload = dict(version=view['version'],indices=[1,0],remove=True)
        preview = self.call('batch-preview',**payload)
        self.assertTrue(all(c['after'] is None for c in preview['changes']))
        self.call('batch-save',**payload,overwrite=True,confirm=True,digest=preview['digest'])
        self.assertEqual(self.call('get')['rules'],view['rules'][2:])
        self.call('undo',id=self.call('history')[0]['id'],confirm=True)
        self.assertEqual(self.call('get')['rules'],view['rules'])

    def test_failed_journal_restores_exact_rule_file_on_edit_and_undo(self):
        edit = dict(rule=dict(self.rates,effective_from='1970-01-01'),
                    version=self.call('get')['version'],replace_index=0,confirm=True)
        before = self.path.read_bytes()
        with patch('opencode_usage.pricing.history.record', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                self.call('save', **edit)
        self.assertEqual(self.path.read_bytes(), before)
        self.call('save', **edit)
        saved = self.path.read_bytes()
        entry = self.call('history')[0]
        with patch('opencode_usage.pricing.history.record', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                self.call('undo',id=entry['id'],confirm=True)
        self.assertEqual(self.path.read_bytes(), saved)
        self.assertTrue(self.call('history')[0]['undoable'])

    def test_shared_file_conflicts_require_explicit_merge(self):
        shared=self.home/'remote.json'
        core.atomic_json(shared,[])
        settings_from_browser(self.context,'price-file-save',dict(path=str(shared)))
        self.call('save',rule=dict(self.rates,effective_from='1970-01-01'),version=self.call('get')['version'],replace_index=0,confirm=True)
        with self.assertRaisesRegex(ValueError,'价格规则冲突'):
            settings_from_browser(self.context,'price-file-save',dict(path='',confirm_local='LOCAL'))
        settings_from_browser(self.context,'price-file-save',dict(path='',merge_shared=True))
        self.assertEqual(self.call('get')['rules'][0]['input'],3)

    def test_edit_one_fixed_rule_backfills_only_missing_and_keeps_metadata(self):
        # These are eligible for a normal refresh but outside this edit's date / model.
        with closing(core.connect(self.ledger)) as db, db:
            db.execute("DELETE FROM reference_costs WHERE message_id IN ('late','other')")
        view = self.call('get')
        self.assertIn('输入 ¥10.0000', view['latest'][0]['rates'])
        self.assertEqual(view['missing'][0]['messages'], 2)
        edit = dict(rule=dict(self.rates, effective_from='1970-01-01', output=0),
                    replace_index=0, version=view['version'])
        self.assertEqual(self.call('preview', **edit)['count'], 1)
        self.assertEqual(self.path.read_bytes(), self.original)
        with self.assertRaises(ValueError):
            self.call('save', **edit)
        self.assertEqual(self.call('save', confirm=True, **edit)['costs'], {'missing': 21})
        rules = self.call('get')['rules']
        self.assertEqual(rules[1:], view['rules'][1:])
        self.assertEqual(rules[0]['input'], 3)
        self.assertEqual(rules[0]['note'], 'preserve me')
        self.assertNotIn('cache_read', rules[0])
        self.assertEqual(self.costs(), dict(a=2, b=2, missing=21))
        backup, = (self.home/'backups').glob('model-prices-before-edit-*.json')
        self.assertEqual(backup.read_bytes(), self.original)
        with self.assertRaisesRegex(ValueError, '已变化'):
            self.call('save', confirm=True, **edit)

    def test_shared_rule_preview_and_fill_keep_message_locks_separate(self):
        row = dict(zip(core.FIELDS, ('main', 's', 1000, 'reverix', 'shared', 1000000, 0, 0, 0, 0, 0)))
        core.store([row, dict(row, message_id='alias', provider='reverix_sdu'),
                    dict(row, message_id='other-channel', provider='reverix_other')], self.ledger)
        rule = dict(provider='reverix', model='shared', effective_from='1970-01-01', input=3, currency='CNY')
        edit = dict(rule=rule, version=self.call('get')['version'])
        self.assertEqual(self.call('preview', **edit)['count'], 2)
        self.assertEqual(self.call('save', confirm=True, **edit)['costs'], {'main':3, 'alias':3})
        self.assertNotIn('other-channel', self.costs())
        with self.assertRaisesRegex(ValueError, '共用价格'):
            self.call('preview', rule=dict(rule, provider='reverix_sdu'))
        self.override(rule=dict(provider='reverix_sdu', model='shared', input=7, currency='CNY'), ids=['alias'])
        self.assertEqual(self.costs()['main'], 3)
        self.assertEqual(self.costs()['alias'], 7)
        self.override(rule={'provider':'reverix_sdu'}, ids=['alias'], mode='auto')
        self.assertEqual(self.costs()['alias'], 3)

    def test_peak_edit_keeps_calendar_and_can_be_undone(self):
        view = self.call('get')
        old = view['rules'][2]
        base = {k: old[k] for k in ('provider', 'model', 'currency', 'effective_from', 'input', 'output', 'cache_read')}
        edit = dict(rule=dict(base, reasoning=5), bands=[dict(old['peak'], input=9)],
                    replace_index=2, version=view['version'])
        self.call('preview', **edit)
        self.assertEqual(self.path.read_bytes(), self.original)
        self.call('save', confirm=True, **edit)
        new = self.call('get')['rules'][2]
        new.pop('updated_at')
        self.assertEqual(new, dict(old, reasoning=5, peak=dict(old['peak'], input=9)))
        self.call('undo', id=self.call('history')[0]['id'], confirm=True)
        self.assertEqual(self.call('get')['rules'], view['rules'])

    def test_supplier_band_edit_preserves_conditions_and_checks_every_rate(self):
        for kind, currency in [('opencode_context', 'USD'), ('reverix_legacy', 'CNY')]:
            with self.subTest(kind=kind):
                rule = dict(self.fixed, currency=currency, pricing_type=kind,
                            tiers=[{'condition':'上下文 > 100', 'input':4, 'output':5}])
                core.atomic_json(self.path, [rule])
                base = {k: rule[k] for k in ('provider','model','effective_from','currency','input')}
                params = dict(rule=base, replace_index=0, version=self.call('get')['version'])
                for invalid in ([], [{'condition':'上下文 > 1'}], [{'input':-1}], [{'reasoning':0}], [None]):
                    with self.assertRaises(ValueError):
                        self.call('save', **params, bands=invalid, confirm=True)
                self.assertEqual(self.call('get')['rules'], [rule])
                self.call('save', **params, bands=[{'input':8}], confirm=True)
                updated = self.call('get')['rules'][0]
                self.assertEqual(updated['tiers'], [{'condition':'上下文 > 100', 'input':8}])
                self.assertEqual(updated['pricing_type'], kind)
                self.assertEqual(updated['note'], 'preserve me')

    def test_live_price_suggestion_keeps_original_usd_and_combined_output(self):
        from datetime import datetime, timezone
        from opencode_usage import prices
        ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        row = dict(zip(core.FIELDS, ('live','s',ms,'live','test',1000,0,0,0,0,0)))
        core.store([row], self.ledger)
        costs = [{'input':1}, {'tier':{'type':'context','size':100}, 'input':2, 'output':4}]
        providers = {'live':{'models':{'test':{'cost':costs}}}}
        with patch.object(prices, 'configured_providers', return_value=providers):
            model = next(m for m in self.call('get')['latest'] if m['provider']=='live')
        self.assertTrue(model['live'])
        self.assertEqual(model['suggested'], dict(input=2, output=4, reasoning=4, currency='USD'))
        self.assertIn('输入 ¥14.0000', model['rates'])

    def test_no_implicit_overwrite_or_flattening_and_recheck_active_path(self):
        view = self.call('get')
        rule = dict(self.rates, effective_from='1970-01-01')
        for index in [None, 1, -1, True, 9]:
            with self.subTest(index=index), self.assertRaises(ValueError):
                self.call('save', rule=rule, confirm=True, replace_index=index, version=view['version'])
        with self.assertRaises(ValueError):
            self.call('save', rule=rule, confirm=True, replace_index=0)
        tier = view['rules'][2]
        flat = {k: tier[k] for k in ['provider', 'model', 'effective_from', 'currency', 'input']}
        with self.assertRaisesRegex(ValueError, '分档'):
            self.call('save', rule=flat, confirm=True, replace_index=2, version=view['version'])
        new = self.home/'shared.json'
        new.write_bytes(self.original)
        core.atomic_json(self.home/'menu-config.json', {'active_price_file': str(new)})
        with self.assertRaisesRegex(ValueError, '已变化'):
            self.call('save', rule=rule, confirm=True, replace_index=0, version=view['version'])
        self.call('save', rule=rule, confirm=True, replace_index=0, version=self.call('get')['version'])
        self.assertEqual(json.loads(new.read_bytes())[0]['input'], 3)
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_override_backs_up_and_changes_only_selected_reference_costs(self):
        payload = dict(rule=dict(self.rates, output=0), ids=['a', 'missing'])
        before = self.costs()
        preview = self.call('override-preview', **payload)
        self.assertEqual(preview['changes'], [dict(id='a', before=2, after=21), dict(id='missing', before=None, after=21)])
        self.assertEqual(self.costs(), before)
        self.assertFalse(safety.backups(self.home))
        self.call('override-save', confirm=True, digest=preview['digest'], **payload)
        backup, = safety.backups(self.home)
        with closing(core.readonly(backup)) as db:
            self.assertEqual(dict(db.execute('SELECT message_id,cost_cny FROM reference_costs')), before)
        reference_costs.refresh(self.ledger, self.home)
        self.assertEqual(self.costs(), dict(before, a=21, missing=21))
        with closing(core.readonly(self.ledger)) as db:
            self.assertEqual(db.execute("SELECT cost FROM usage WHERE message_id='a'").fetchone(), (1,))
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_invalid_or_changed_selections_never_partially_applied(self):
        before = self.costs()
        for ids in [[], ['a', 'a'], ['a', 'missing'], ['a', 'gone'], ['a', 'other'], ['a', 1]]:
            with self.subTest(ids=ids), self.assertRaises(ValueError):
                self.call('override-preview', rule=self.rates, ids=ids)
        payload = dict(rule=self.rates, ids=['a'])
        digest = self.call('override-preview', **payload)['digest']
        for options in [dict(digest=digest), dict(confirm=True), dict(confirm=True, digest=digest, ids=['b']),
                        dict(confirm=True, digest=digest, rule=dict(self.rates, input=0))]:
            with self.assertRaises(ValueError):
                self.call('override-save', **{**payload, **options})
        with patch.object(safety, 'backup', side_effect=OSError('full')), self.assertRaises(OSError):
            self.call('override-save', confirm=True, digest=digest, **payload)
        core.atomic_json(self.home/'report-settings.json', {'usd_to_cny': 8})
        with self.assertRaisesRegex(ValueError, '重新预览'):
            self.call('override-save', confirm=True, digest=digest, **payload)
        self.assertEqual(self.costs(), before)
        self.assertFalse(safety.backups(self.home))
