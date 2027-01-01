from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from opencode_usage import (automation, backup_gzip, core, dashboard, expenses, maintenance, prices,
                            reference_costs, safety, sync, workspace_backup)
from opencode_usage.live_report import LiveReport


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root/'workspace'
        self.ledger = self.home/'ledger.db'
        for mock in (patch.object(Path,'home',return_value=self.root),patch.object(core,'DEFAULT_LEDGER',self.ledger)):
            mock.start()
            self.addCleanup(mock.stop)
        self.row = dict(zip(core.FIELDS, ('m','s',100,'p','m',1000000,0,0,0,0,1)))
        self.config = dict(device_name='local',auto_discover_db=False)
        core.atomic_json(self.home/'menu-config.json',self.config)
        core.store([self.row], self.ledger,{'m':[{'id':'local','name':'local'}]})
        reference_costs.refresh(self.ledger,self.home)

    def test_corrupt_declaration_rejected_at_every_intake(self):
        path=self.root/'data.json'
        data=core.export_data(self.ledger,'local')
        data['records'][0]['input']+=1
        core.atomic_json(path,data)
        for fn in (lambda:sync.import_snapshot(path,self.ledger),
                   lambda:core.report([path],self.root/'out.html'),
                   lambda:sync.accept(self.home,path,data,self.ledger)):
            with self.assertRaisesRegex(ValueError,'哈希无效'):
                fn()
        self.assertEqual(core.export_data(self.ledger,'local')['records'],[self.row])
        data.pop('content_hash')
        core.atomic_json(path,data)
        self.assertEqual(sync.import_snapshot(path,self.ledger),0)

    def test_newer_metadata_survives_stale_source_and_empty_title(self):
        with closing(core.connect(self.ledger)) as db,db:
            core.metadata_schema(db)
            core.merge_metadata(db,'s','new','/new',200)
        source=self.root/'source.db'
        with closing(sqlite3.connect(source)) as db,db:
            db.execute('CREATE TABLE session(id,title,directory,time_created,time_updated)')
            db.execute("INSERT INTO session VALUES ('s','old','/old',0,100)")
        dashboard.refresh_metadata(source,self.ledger)
        with closing(core.connect(self.ledger)) as db,db:
            self.assertEqual(db.execute('SELECT title,project,time_updated FROM session_meta').fetchone(),('new','/new',200))
            core.merge_metadata(db,'s',None,'/newer',300)
            self.assertEqual(db.execute('SELECT title,project FROM session_meta').fetchone(),('new','/newer'))

    def test_optional_lock_exchange_keeps_conflicting_local_lock(self):
        rule=dict(provider='p',model='m',input=9,currency='CNY')
        def lock(amount):
            result=prices.override_messages(self.home,rule,['m'],mode='total',amount=amount)
            prices.override_messages(self.home,rule,['m'],mode='total',amount=amount,save=True,digest=result['digest'])
        lock(12)
        folder=self.root/'exchange'
        config=dict(self.config,exchange=str(folder))
        path=folder/'local.snapshot.json'
        sync.publish(self.home,self.ledger,'local',config)
        self.assertNotIn('price_locks',core.verified_snapshot(path))
        config['sync_locks']=True
        target=self.root/'target'
        core.atomic_json(target/'menu-config.json',{'sync_locks':True})
        for amount in (12,19):
            lock(amount)
            sync.publish(self.home,self.ledger,'local',config)
            data=core.verified_snapshot(path)
            self.assertEqual(data['price_locks']['m']['amount'],amount)
            sync.accept(target,path,data,target/'ledger.db')
            reference_costs.refresh(target/'ledger.db',target)
            with closing(core.readonly(target/'ledger.db')) as db:
                self.assertEqual(db.execute('SELECT cost_cny FROM reference_costs').fetchone(),(12,))

    def test_expenses_budget_and_independent_workspace_recovery(self):
        state=expenses.manage(self.home,'expenses-get',{})
        event=dict(provider='p',date='2026-12-01',kind='月预算',amount=25)
        request=dict(row=event,confirm=True,version=state['version'])
        saved=expenses.manage(self.home,'expenses-save',request)
        with self.assertRaises(ValueError):
            expenses.manage(self.home,'expenses-save',request)
        with self.assertRaises(ValueError):
            expenses.manage(self.home,'expenses-save',dict(request,version=saved['version']))
        dest=workspace_backup.create(self.home)
        backup=workspace_backup.manage(self.home,'backup-inspect',{})[0]
        self.assertEqual(backup['count'],1)
        workspace_backup.manage(self.home,'workspace-recover',dict(name=dest.name,confirm=True))
        restored,=self.root.glob('workspace-recovered-*')
        self.assertEqual(expenses.manage(restored,'expenses-get',{}),saved)
        (dest/'menu-config.json').write_bytes(b'{}')
        with self.assertRaises(ValueError):
            workspace_backup.verify(dest)

    def test_auto_reuse_requires_matching_backup_report_and_prices(self):
        maintenance.refresh_backup(self.home)
        maintenance.refresh_backup(self.home)
        self.assertEqual(len(safety.backups(self.home)),1)
        def report():
            return maintenance.refresh_report(self.home,'local',[],self.config,False)
        self.assertEqual(report(),(True,False))
        self.assertEqual(report(),(True,True))
        core.atomic_json(self.home/'report-settings.json',{'usd_to_cny':8})
        self.assertEqual(report(),(True,False))
        core.atomic_json(self.home/'model-prices.json',{})
        result=automation.diagnose(self.home,self.config)
        self.assertFalse(result['ok'])
        self.assertIn('pricing',[c['name'] for c in result['checks'] if not c['ok']])

    def test_unchanged_refresh_backup_reuses_verified_gzip(self):
        core.atomic_json(self.home/'menu-config.json',dict(self.config,compress_backups=True))
        with patch.dict(safety._VERIFIED_KEEPERS,clear=True), \
                patch.object(backup_gzip,'expand',wraps=backup_gzip.expand) as expanded:
            maintenance.refresh_backup(self.home)
            selected=safety.backups(self.home)[0]
            self.assertEqual(expanded.call_count,1)
            with patch.object(safety,'_verify_backup',wraps=safety._verify_backup) as verified:
                maintenance.refresh_backup(self.home)
                maintenance.refresh_backup(self.home)
            verified.assert_not_called()
            self.assertEqual(expanded.call_count,1)
        self.assertEqual(safety.backups(self.home),[selected])

    def test_changed_refresh_backup_is_fully_verified(self):
        core.atomic_json(self.home/'menu-config.json',dict(self.config,compress_backups=True))
        maintenance.refresh_backup(self.home)
        selected=safety.backups(self.home)[0]
        damaged=bytearray(selected.read_bytes())
        damaged[-1]^=1
        selected.write_bytes(damaged)
        info=selected.stat()
        os.utime(selected,ns=(info.st_atime_ns,info.st_mtime_ns+4_000_000_000))
        with patch.object(safety,'_verify_backup',wraps=safety._verify_backup) as verified:
            maintenance.refresh_backup(self.home)
        self.assertEqual(verified.call_count,1)
        self.assertEqual(verified.call_args.args[0],selected)
        self.assertEqual(len(safety.backups(self.home)),2)
        self.assertNotEqual(safety.backups(self.home)[0],selected)

    def test_incremental_and_reconciliation(self):
        source=self.root/'input.db'
        def insert(i):
            with closing(sqlite3.connect(source)) as db,db:
                db.execute('CREATE TABLE IF NOT EXISTS session_message(id,session_id,time_created,time_updated,type,data)')
                db.execute('INSERT INTO session_message VALUES(?,?,?,?,?,?)',
                           (str(i),'s',i,i,'assistant',json.dumps({'tokens':{'input':i}})))
        def collect():
            with closing(core.readonly(source)) as db:
                return core.collect(db,self.ledger,'local','local',incremental=True)
        insert(1);insert(400000)
        self.assertEqual(collect(),2)
        self.assertEqual(collect(),0)
        insert(800000)
        self.assertEqual(collect(),2)
        with closing(core.connect(self.ledger)) as db,db:
            db.execute('UPDATE collection_cursor SET full_ms=0')
        self.assertEqual(collect(),3)

    def test_scheduler_reports_partial_success_and_stops(self):
        scheduler = maintenance.Scheduler()
        calls = []
        def refresh():
            calls.append('run')
            return dict(ok=False,errors=['export: unavailable'],report_updated=True)
        with patch.object(scheduler.stop,'wait',side_effect=[False,False,True]), \
                patch.object(maintenance.time,'monotonic',side_effect=[0,55,60,61]):
            scheduler.start(self.home,dict(refresh_minutes=1),refresh)
            scheduler.close()
        self.assertEqual(calls,['run'])
        self.assertFalse(scheduler.thread.is_alive())
        status = maintenance.load(self.home/'.state/scheduled.json')
        self.assertTrue(status['updated'])
        self.assertFalse(status['ok'])

    def test_opt_in_after_receipt_can_receive_old_manual_total(self):
        with closing(core.connect(self.ledger)) as db, db:
            db.execute("UPDATE reference_costs SET source='手动覆盖',cost_cny=9")
        core.store([dict(self.row,created_ms=101)],self.ledger)
        reference_costs.refresh(self.ledger,self.home)
        folder = self.root/'exchange'
        sync.publish(self.home,self.ledger,'local',dict(self.config,exchange=str(folder),sync_locks=True))
        path = folder/'local.snapshot.json'
        data = core.verified_snapshot(path)
        self.assertEqual(data['price_locks']['m'],dict(mode='total',amount=9))
        target = self.root/'other'
        sync.accept(target,path,data,target/'ledger.db')
        self.assertTrue(sync.skip_received(target,data,path))
        core.atomic_json(target/'menu-config.json',dict(sync_locks=True))
        self.assertFalse(sync.skip_received(target,data,path))
        sync.accept(target,path,data,target/'ledger.db')
        self.assertTrue(sync.skip_received(target,data,path))
        reference_costs.refresh(target/'ledger.db',target)
        with closing(core.readonly(target/'ledger.db')) as db:
            self.assertEqual(db.execute('SELECT cost_cny FROM reference_costs').fetchone(),(9,))

    def test_compact_view_preserves_script_and_data_on_lf_and_crlf(self):
        report = self.home/'reports/report.html'
        title = '中文  </script>\r\nlet DATA = ;\nconst ORIGINAL = DATA;'
        with closing(core.connect(self.ledger)) as db, db:
            core.metadata_schema(db)
            core.merge_metadata(db, 's', title, '/project', 200)
        dashboard.render(self.ledger, report, local_sessions=[])
        original = report.read_bytes()
        self.assertNotIn(b'\r\n', original)
        server = LiveReport(report)
        server.threshold = 0
        for newline in (b'\n', b'\r\n'):
            with self.subTest(newline=newline):
                raw = original.replace(b'\n', newline)
                report.write_bytes(raw)
                html = server.read()
                head, body = html.split(newline + b'let DATA = ', 1)
                data, tail = body.split(b';' + newline + b'const ORIGINAL = DATA;', 1)
                self.assertTrue(raw.startswith(head) and raw.endswith(tail))
                self.assertNotIn(b'</script>', data)
                payload = json.loads(data)
                self.assertEqual(payload['groups'][0][3], title)
                self.assertEqual(payload['points'][0][2], 'm')
                self.assertNotIn('rows', payload)
                self.assertEqual(server.read(), html)
                records = server.page(dict(version=payload['paged'], indices=[0]))
                self.assertEqual(records[0]['message_id'], 'm')
                self.assertEqual(report.read_bytes(), raw)

    def test_compact_view_falls_back_for_unknown_payload_and_clears_pages(self):
        report = self.home/'report.html'
        dashboard.render(self.ledger, report, local_sessions=[])
        server = LiveReport(report)
        server.threshold = 0
        server.read()
        version = server.version
        for body in (b'{}', b'{"rows":[{}]}', b'not json'):
            raw = b'\nlet DATA = ' + body + b';\r\nconst ORIGINAL = DATA;\n// OCU compact view'
            report.write_bytes(raw)
            self.assertEqual(server.read(), raw)
            self.assertIsNone(server.version)
            with self.assertRaises(ValueError):
                server.page(dict(version=version, indices=[0]))

    def test_compact_view_invalidates_detail_requests_on_report_change(self):
        report=self.home/'reports/report.html'
        dashboard.render(self.ledger,report,local_sessions=[])
        server=LiveReport(report)
        server.threshold=0
        self.assertIn(b'"points":[',server.read())
        req=dict(version=server.version,indices=[0])
        self.assertEqual(server.page(req)[0]['message_id'],'m')
        report.write_bytes(b'new')
        with self.assertRaises(ValueError):
            server.page(req)
