"""Optional real-browser integration tests using isolated sample data."""
import csv
import io
import os
import re
import sqlite3
import unittest
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None

from opencode_usage import core, dashboard, menu, report_server
import test_sync


@contextmanager
def _chromium_browser():
    # Playwright creates a disposable profile. Redirecting HOME can break macOS
    # keychain lookup; only launch a system browser if explicitly requested.
    browser_path = os.environ.get('OCU_BROWSER_PATH') or None
    with sync_playwright() as playwright:
        with playwright.chromium.launch(headless=True, executable_path=browser_path) as browser:
            yield browser


def _message(sid, day, model, tokens, provider='demo', *, mid=None, hour=0):
    ms = int(datetime(2024, 5, day, hour, tzinfo=timezone.utc).timestamp() * 1000)
    return dict(message_id=mid or f'{sid}-{day}-{provider}', session_id=sid, created_ms=ms, provider=provider,
                model=model, input=tokens, output=0, reasoning=0, cache_read=0, cache_write=0, cost=0)


def _offline_report(home, rows, sessions, sources, local_sessions=()):
    ledger, report = home/'ledger.db', home/'report.html'
    core.atomic_json(home/'report-settings.json', {'timezone_offset': 0, 'free_providers': ['demo']})
    core.store(rows, ledger, sources)
    with closing(sqlite3.connect(ledger)) as db, db:
        dashboard.metadata_schema(db)
        db.executemany('INSERT INTO session_meta(session_id,title,project) VALUES (?,?,?)', sessions)
    with patch.object(Path, 'home', return_value=home):
        dashboard.render(ledger, report, local_sessions=list(local_sessions))
    return report


def _project_report(home, *, beta_project='/beta/app', device_name=None):
    # The latest seven days are May 8–14; both apps used the retired model in the prior week.
    rows = [_message('alpha', 14, 'active', 73), _message('draft', 7, 'retired', 37),
            _message('beta', 14, 'retired', 7000), _message('beta', 7, 'retired', 9000),
            _message('loose', 14, 'unassigned', 5), _message('alpha', 14, 'active', 8000, 'other')]
    sources = {r['message_id']: [{'id': 'beta-device', 'name': device_name}] for r in rows
               if device_name and r['session_id'] == 'beta'}
    sessions = [('alpha', 'Alpha rollout', '/alpha/app'), ('draft', 'Alpha prototype', '/alpha/app'),
                ('beta', 'Beta outlier', beta_project), ('loose', 'No recorded path', None)]
    local = {'会话ID': 'local', '会话标题': 'Local scratchpad', '目录': beta_project, '模型': 'other/offline',
             '总token': 11, '已记录花费CNY': 0, '状态': '未归档', '最近更新北京时间': '2024-05-01 08:00'}
    return _offline_report(home, rows, sessions, sources, [local])


@contextmanager
def _drilldown_page():
    rows = [_message('flight-copy', 14, 'freight', n, 'unpriced', mid=f'batch-{n:03}') for n in range(103, 0, -1)]
    rows += [_message('flight', 14, 'beacon', 80, mid='batch-free'),
             _message('flight', 14, 'beacon', 3, 'unpriced', mid='later', hour=12),
             _message('flight', 13, 'beacon', 2, mid='previous'),
             dict(_message('flight-copy', 15, 'freight', 1, 'unpriced', mid='batch-priced'), cost=1)]
    sources = {r['message_id']: [{'id': 'dock', 'name': 'Sample dock'}] for r in rows}
    # Off-device: one exact (session, date, hour) collision and a different highest-use day.
    rows += [_message('flight', 14, 'beacon', 900, 'unpriced', mid='batch-away'),
             _message('flight-copy', 13, 'freight', 10000, 'unpriced', mid='away-peak')]
    sessions = [(sid, 'Parallel survey', '/sample/dock') for sid in ('flight', 'flight-copy')]
    with TemporaryDirectory() as folder, _chromium_browser() as browser, browser.new_context(offline=True) as context:
        page = context.new_page()
        page.goto(_offline_report(Path(folder), rows, sessions, sources).resolve().as_uri())
        page.locator('#gdevice').select_option('dock')
        yield page


def _enter_flight_scope(page, trigger):
    trigger.press('Enter')
    dialog = page.locator('#activity-dialog')
    detail = dialog.locator('#activity-day-detail')
    expect(detail.locator('button[data-session]').filter(has_text='Parallel survey')).to_have_count(2)
    # Choose by its model contribution, not the shared title or button order.
    detail.get_by_role('row').filter(has_text='beacon').locator('button[data-session]').press('Enter')
    expect(dialog).to_be_hidden()
    expect(page.locator('details#message-details #message-scope-clear')).to_be_focused()


def _export_messages(page):
    with page.expect_download() as download:
        page.locator('#export-filtered').click()
    with Path(download.value.path()).open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


@unittest.skipUnless(sync_playwright, 'Playwright is optional')
class BrowserIntegrationTests(unittest.TestCase):
    def setUp(self):
        # Keep OCU pricing and workspace discovery separate from the browser's OS home.
        isolated = TemporaryDirectory()
        self.addCleanup(isolated.cleanup)
        home = patch.object(Path, 'home', return_value=Path(isolated.name))
        home.start()
        self.addCleanup(home.stop)

    def test_compact_finance_preferences_backup_and_bulk_undo(self):
        from threading import Event, Lock
        from types import SimpleNamespace
        from opencode_usage import reference_costs, web_actions
        from opencode_usage.live_report import LiveReport
        with TemporaryDirectory() as folder, _chromium_browser() as browser:
            home = Path(folder)
            ledger, report = home/'ledger.db', home/'reports/report.html'
            core.atomic_json(home/'prices/model-prices.json', [
                dict(provider='demo', model='chosen', effective_from='2024-01-01', input=2)])
            core.store([_message('sample', 1, 'chosen', 1000000, mid=f'id-{i}') for i in range(101)], ledger)
            reference_costs.refresh(ledger, home, providers={})
            dashboard.render(ledger, report, local_sessions=[])
            # Load a report exported by a previous Windows build, then regenerate it on save.
            report.write_bytes(report.read_bytes().replace(b'\n', b'\r\n'))
            context = SimpleNamespace(home=home, device='local', config={'check_updates': False},
                                      operation_lock=Lock(), restart_required=Event())
            def settings(action, data):
                return web_actions.settings_from_browser(context, action, data)
            with patch.object(core, 'DEFAULT_LEDGER', ledger), patch.object(core, 'DEFAULT_DB', home/'unused.db'), \
                    patch.object(LiveReport, 'threshold', 0), patch.object(Path, 'home', return_value=home), \
                    report_server.start(report, settings=settings, session_action=lambda *_: []) as url:
                page = browser.new_page()
                page.add_init_script("Object.defineProperty(crypto,'randomUUID',{value:undefined})")
                page.set_default_timeout(6000)
                errors = []
                page.on('pageerror', lambda e: errors.append(str(e)))
                page.goto(url)
                page.wait_for_function('preferencesReady')
                self.assertTrue(page.evaluate('!!ORIGINAL.paged'))
                self.assertTrue(page.evaluate('ORIGINAL.rows.every(r=>r.price_source)'))
                expect(page.locator('#tab th[data-k="price_source"]')).to_have_count(1)
                page.click('#trend-view [data-view="models"]')
                page.select_option('#trend-metric', 'cost')
                page.locator('#activity-chart [data-day]').first.press('Enter')
                expect(page.locator('.day-model')).to_contain_text('¥202.00')
                page.click('#activity-close')
                page.click('#trend-view [data-view="overview"]')
                page.click('#nav-costs')
                expect(page.locator('#cost-table')).to_contain_text('¥202.00')
                page.select_option('#cost-group', 'device')
                expect(page.locator('#cost-table')).to_contain_text('来源未知')
                page.set_viewport_size({'width': 320, 'height': 760})
                self.assertTrue(page.locator('#cost-table').evaluate('el=>el.scrollWidth<=el.clientWidth+1'))
                page.click('#theme-toggle')
                page.click('#view-options summary')
                page.fill('#auto-minutes', '10')
                page.click('#auto-save')
                expect(page.locator('#auto-status')).to_contain_text('已保存')
                page.click('#nav-expenses')
                expect(page.locator('#expense-status')).to_be_empty()
                page.fill('#expense-provider', 'demo')
                page.fill('#expense-amount', '12.5')
                page.click('#expense-form .primary')
                expect(page.locator('#expense-kpis')).to_contain_text('¥12.50')
                for selector in ('#expenses-dialog', '#expense-rows', '#expense-by-provider'):
                    self.assertTrue(page.locator(selector).evaluate('el=>el.scrollWidth<=el.clientWidth+1'), selector)
                page.click('#expenses-dialog [data-close-dialog]')
                page.click('#nav-backups')
                expect(page.locator('#backup-info')).to_contain_text('共')
                page.click('#snapshot-workspace')
                backup_button = page.locator('#snapshot-workspace')
                expect(backup_button).to_be_enabled(timeout=20000)
                expect(page.locator('#backup-info')).to_contain_text('已校验完整备份')
                expect(page.locator('#backup-table')).to_contain_text('恢复副本', timeout=20000)
                self.assertTrue(page.locator('#backup-table').evaluate('el=>el.scrollWidth<=el.clientWidth+1'))
                page.click('#backups-dialog [data-close-dialog]')
                page.set_viewport_size({'width': 1280, 'height': 900})
                page.click('#message-details summary')
                expect(page.locator('#tab tbody tr')).to_have_count(100)
                page.locator('[data-row-price]').first.click()
                expect(page.locator('#selected-count')).to_contain_text('已选 1 条')
                page.fill('#price-query', '')
                page.click('#price-clear')
                page.locator('#price-rows input').first.check()
                page.click('#price-next')
                page.locator('#price-rows input').first.check()
                page.select_option('#lock-mode', 'total')
                page.fill('#lock-amount', '5')
                page.click('#price-save')
                expect(page.locator('#confirm-message')).to_contain_text('¥4 → ¥10')
                with page.expect_navigation():
                    page.click('#confirm-accept')
                page.wait_for_function('preferencesReady')
                self.assertTrue(page.evaluate('preferences.dark'))
                self.assertEqual(page.evaluate('DATA.rows.reduce((s,r)=>s+r.cost,0)'), 208)
                page.click('#prices-open')
                expect(page.locator('.price-card')).to_have_count(1)
                page.click('#price-history')
                page.click('#price-journal > details > summary')
                expect(page.locator('#price-journal')).to_contain_text('已知合计 ¥4 → ¥10')
                page.click('[data-undo]')
                with page.expect_navigation():
                    page.click('#confirm-accept')
                self.assertEqual(page.evaluate('DATA.rows.reduce((s,r)=>s+r.cost,0)'), 202)
                self.assertEqual(errors, [])

    def test_edit_fixed_price_and_override_one_message(self):
        from threading import Event, Lock
        from types import SimpleNamespace
        from opencode_usage import reference_costs, web_actions
        with TemporaryDirectory() as folder, _chromium_browser() as browser:
            home = Path(folder)
            ledger, report = home/'ledger.db', home/'reports/report.html'
            path = home/'prices/model-prices.json'
            core.atomic_json(path, [dict(provider='demo', model='chosen', effective_from='2024-01-01', input=2),
                                    dict(provider='demo', model='other', effective_from='2024-01-01', input=1)])
            core.store([_message('sample', 1, 'chosen', 1000000, mid='first'),
                        _message('sample', 2, 'chosen', 1000000, mid='second')], ledger)
            reference_costs.refresh(ledger, home, providers={})
            dashboard.render(ledger, report, local_sessions=[])
            context = SimpleNamespace(home=home, device='local', config={'check_updates': False},
                                      operation_lock=Lock(), restart_required=Event())
            def settings(action, data):
                return web_actions.settings_from_browser(context, action, data)
            with patch.object(core, 'DEFAULT_LEDGER', ledger), patch.object(core, 'DEFAULT_DB', home/'unused.db'), \
                    report_server.start(report, settings=settings, session_action=lambda *_: []) as url:
                page = browser.new_page(viewport={'width': 390, 'height': 900})
                with page.expect_response(lambda r: r.url.endswith('/settings-get')):
                    page.goto(url)
                page.locator('#prices-open').click()
                expect(page.locator('#price-latest')).to_have_attribute('aria-pressed','true')
                expect(page.locator('.price-card')).to_have_count(1)
                expect(page.locator('#price-editor')).to_be_hidden()
                page.get_by_role('button', name='编辑价格', exact=True).click()
                expect(page.locator('#price-input')).to_have_value('2')
                expect(page.locator('#price-date')).to_have_value('2024-01-01')
                expect(page.locator('#price-list')).to_be_hidden()
                page.set_viewport_size({'width':320,'height':800})
                for key in ('#price-editor-title','#price-copy','#price-free'):
                    self.assertLess(page.locator(key).bounding_box()['height'], 44)
                page.click('#price-back')
                page.click('#price-files')
                expect(page.locator('.price-card')).to_have_count(2)
                for width in (320, 740, 390):
                    page.set_viewport_size({'width':width,'height':900})
                    for selector in ('#prices-dialog','#price-rules'):
                        self.assertTrue(page.locator(selector).evaluate('e=>e.scrollWidth<=e.clientWidth+1'), (width,selector))
                page.locator('.price-card input').first.check()
                page.locator('#price-search').fill('other')
                expect(page.locator('#rule-selection')).to_contain_text('已选 1 条')
                page.locator('#price-search').fill('chosen')
                expect(page.locator('.price-card input')).to_be_checked()
                page.click('#rule-adjust')
                page.fill('#confirm-input', '0.8')
                page.click('#confirm-accept')
                expect(page.locator('#confirm-message')).to_contain_text('倍率 1 → 0.8')
                expect(page.locator('#confirm-details pre')).to_be_hidden()
                page.click('#confirm-details summary')
                expect(page.locator('#confirm-details pre')).to_contain_text('"multiplier": 0.8')
                page.click('#confirm-cancel')
                page.click('#rule-clear')
                expect(page.locator('#rule-delete')).to_be_disabled()
                page.locator('.price-card button').click()
                expect(page.locator('#price-model')).to_have_attribute('readonly', '')
                page.locator('#price-input').fill('4')
                page.locator('#price-save').click()
                expect(page.locator('#confirm-message')).to_contain_text('原单价')
                expect(page.locator('#confirm-details')).to_be_hidden()
                page.locator('#confirm-cancel').click()
                page.locator('#price-save').click()
                page.locator('#confirm-accept').click()
                expect(page.locator('#price-feedback')).to_contain_text('价格已保存')
                page.locator('#price-latest').click()
                expect(page.locator('#price-rules')).to_contain_text('输入 ¥4.0000')
                page.locator('#price-files').click()
                page.locator('.price-card').filter(has_text='chosen').locator('button').click()
                page.locator('#price-override').check()
                page.locator('#price-query').fill('first')
                page.locator('#price-rows input').check()
                page.locator('#price-save').click()
                expect(page.locator('#confirm-message')).to_contain_text('first：¥2 → ¥4')
                page.locator('#confirm-accept').click()
                expect(page.locator('#price-feedback')).to_contain_text('已覆盖 1 条')
                self.assertEqual(page.evaluate('DATA.rows.reduce((s,r)=>s+r.cost,0)'), 6)
                page.reload()
                self.assertEqual(page.evaluate('Object.fromEntries(DATA.rows.map(r=>[r.message_id,r.cost]))'),
                                 {'first': 4, 'second': 2})

    def test_price_shortcuts_and_peak_editor_on_small_screen(self):
        from threading import Event, Lock
        from types import SimpleNamespace
        from opencode_usage import reference_costs, web_actions
        from opencode_usage.price_migration import deepseek_rules
        with TemporaryDirectory() as folder, _chromium_browser() as browser:
            home=Path(folder)
            ledger, report=home/'ledger.db', home/'reports/report.html'
            rule=deepseek_rules()[0]
            shared = dict(provider='reverix', model='shared', input=2, effective_from='2024-01-01')
            core.atomic_json(home/'prices/model-prices.json', [rule, shared])
            core.store([_message('peak', 1, rule['model'], 500, provider='deepseek'),
                        _message('main', 3, 'shared', 500, provider='reverix'),
                        _message('sdu', 2, 'shared', 500, provider='reverix_sdu'),
                        _message('a', 1, 'no-price', 100), _message('b', 3, 'no-price', 200)], ledger)
            reference_costs.refresh(ledger, home, providers={})
            dashboard.render(ledger, report, local_sessions=[])
            ctx=SimpleNamespace(home=home, device='local', config={'check_updates':False},
                                operation_lock=Lock(), restart_required=Event())
            def settings(action, data):
                return web_actions.settings_from_browser(ctx, action, data)
            with patch('opencode_usage.actions.show_report',return_value={}), \
                    report_server.start(report, settings=settings, session_action=lambda *_: []) as url:
                page=browser.new_page(viewport={'width':320,'height':800})
                page.goto(url)
                page.wait_for_function('preferencesReady')
                page.click('#prices-open')
                page.get_by_role('button',name='补充价格',exact=True).click()
                expect(page.locator('#price-date')).to_have_value('2024-05-01')
                expect(page.locator('#price-model')).to_have_value('no-price')
                expect(page.locator('#price-hint')).to_contain_text('2 条缺价')
                page.click('#price-back')
                page.locator('.price-card').filter(has_text='deepseek-flash').locator('button').click()
                expect(page.locator('#price-summary')).to_contain_text('不限起始日期')
                expect(page.locator('#price-input')).to_have_value('1')
                expect(page.locator('#price-cache_write')).to_be_hidden()
                peak=page.locator('#price-bands input[data-field="input"]')
                expect(peak).to_have_value('2')
                self.assertTrue(page.locator('#prices-dialog').evaluate('e=>e.scrollWidth<=e.clientWidth+1'))
                peak.fill('3')
                page.click('#price-save')
                expect(page.locator('#confirm-message')).to_contain_text('峰时价：输入 2 → 3')
                page.click('#confirm-accept')
                expect(page.locator('#price-feedback')).to_contain_text('价格已保存')
                saved=settings('prices-get', {})['rules'][0]
                self.assertEqual(saved['peak']['input'], 3)
                self.assertEqual(saved['holidays'], rule['holidays'])
                page.locator('.price-card').filter(has_text='reverix_sdu').locator('button').click()
                expect(page.locator('#price-summary')).to_contain_text('reverix、reverix_sdu')
                expect(page.locator('#price-input')).to_have_value('2')
                page.check('#price-override')
                expect(page.locator('#price-rows tr')).to_have_count(1)
                expect(page.locator('#price-rows')).to_contain_text('sdu-2-reverix_sdu')
                page.uncheck('#price-override')
                page.fill('#price-input', '3')
                page.click('#price-save')
                expect(page.locator('#confirm-message')).to_contain_text('共用此价格')
                page.click('#confirm-accept')
                shared_rows=page.locator('.price-card').filter(has_text='reverix')
                expect(shared_rows.filter(has_text='输入 ¥3.0000')).to_have_count(2)
                self.assertEqual(len(settings('prices-get', {})['rules']), 2)
                page.click('#price-recalc')
                expect(page.locator('#lock-mode')).to_have_value('auto')
                expect(page.locator('#lock-project option').first).to_have_text('全部项目')
                expect(page.locator('#lock-exclude')).to_be_checked()

    def test_offline_peak_day_and_hour_message_drilldown(self):
        with _drilldown_page() as page:
            summary = page.locator('details#message-details > summary')
            search, rows = page.get_by_label('搜索消息'), page.locator('#tab tbody tr')
            device = page.locator('#gdevice')
            overview = page.locator('#gdate, #gprovider, #gmodel, #gproject-clear, .k-value')
            before = overview.all_inner_texts()
            summary.press('Enter')
            search.fill('batch-')
            expect(page.locator('#count')).to_contain_text('105 条')
            summary.press('Enter')  # Start the drill with the message disclosure closed.

            _enter_flight_scope(page, page.locator('#activity-stats').get_by_role('button', name=re.compile('最高用量日')))
            expect(search).to_have_value('')
            expect(page.locator('#tab th[data-k="tot"]')).to_have_attribute('aria-sort', 'descending')
            expect(rows).to_have_count(2)
            self.assertEqual([r['消息ID'] for r in _export_messages(page)], ['batch-free', 'later'])
            self.assertEqual(overview.all_inner_texts(), before)
            expect(device).to_have_value('dock')

            page.get_by_role('button', name='放大趋势').press('Enter')
            midnight = page.locator('#activity-chart').get_by_role('button', name=re.compile('2024-05-14 00:00'))
            _enter_flight_scope(page, midnight)
            expect(rows).to_have_text([re.compile('2024-05-14 00:00')])  # Hour zero is not the whole day.
            search.fill('no-matching-message')
            expect(rows).to_have_count(0)
            device.select_option('unknown')  # A global change discards the drill, not the original query.
            expect(page.locator('#message-scope-clear')).to_be_hidden()
            expect(search).to_have_value('batch-')
            expect(rows).to_have_text([re.compile('900')])  # batch-away only

    def test_daily_model_switch_hide_and_message_drilldown(self):
        with _drilldown_page() as page:
            page.set_default_timeout(5000)
            errors = []
            page.on('pageerror', lambda e: errors.append(str(e)))
            overview = page.locator('.k-value,#activity-insights,#activity-heatmap')
            before = overview.all_inner_texts()
            target = page.locator('#activity-chart [data-day="2024-05-14"]')
            target.press('Enter')
            expect(page.locator('#activity-day-detail button[data-session]')).to_have_count(2)
            page.click('#activity-view [data-view="models"]')
            models = page.locator('.day-model')
            expect(models).to_have_count(2)
            expect(models.first).to_contain_text('freight')
            expect(models.first).to_contain_text('98.5%')
            expect(models.last).to_contain_text('83 Token')
            expect(models.last).to_contain_text('demo、unpriced')
            page.click('#day-visible')
            page.fill('#distribution-query', 'FREI')
            page.locator('#distribution-options').get_by_label('freight', exact=True).uncheck()
            page.click('#distribution-done')
            expect(models).to_have_count(1)
            expect(models).to_contain_text('100.0%')
            expect(page.locator('#activity-day-detail .activity-stats')).to_contain_text('83 Token')
            page.select_option('#day-metric', 'cost')
            expect(models).to_contain_text('缺价')
            page.click('#activity-view [data-view="sessions"]')
            expect(page.locator('#activity-day-detail button[data-session]')).to_have_count(2)
            expect(page.locator('#activity-day-detail .activity-stats')).to_contain_text('5.44 K Token')
            page.click('#activity-close')
            page.click('#trend-view [data-view="models"]')
            expect(page.locator('#trend-metric')).to_have_value('cost')
            expect(page.locator('#trend-status')).to_contain_text('缺价')
            page.select_option('#trend-metric', 'total')
            page.click('#trend-visible')
            options = page.locator('#distribution-options label')
            expect(options.filter(has_text='beacon').locator('small')).to_have_text('100.0%')
            expect(options.filter(has_text='freight').locator('i')).to_have_count(0)
            page.click('#distribution-done')
            self.assertEqual(overview.all_inner_texts(), before)
            page.reload()
            page.click('#trend-view [data-view="models"]')
            expect(page.locator('#trend-visible')).to_contain_text('隐藏 1')
            page.click('#trend-visible')
            page.locator('#distribution-options').get_by_label('beacon').uncheck()
            page.click('#distribution-done')
            expect(page.locator('#trend-status')).to_contain_text('没有可见用量')
            page.click('#trend-visible')
            page.click('#distribution-all')
            page.click('#distribution-done')
            expect(page.locator('#trend-status')).to_be_hidden()
            expect(target).to_have_attribute('aria-label', re.compile('freight：5.36 K Token'))
            target.click()
            expect(page.locator('#activity-view [data-view="models"]')).to_have_attribute('aria-pressed', 'true')
            models.filter(has_text='beacon').click()
            expect(page.locator('#message-scope-clear')).to_contain_text('仅此模型：2024-05-14 · beacon')
            self.assertEqual([r['消息ID'] for r in _export_messages(page)], ['batch-free', 'later'])
            page.click('#message-scope-clear')
            page.click('#trend-zoom-in')
            midnight = page.locator('#activity-chart [data-day="2024-05-14"][data-hour="0"]')
            midnight.press('Enter')
            expect(models.filter(has_text='beacon')).to_contain_text('80 Token')
            models.filter(has_text='beacon').click()
            self.assertEqual([r['消息ID'] for r in _export_messages(page)], ['batch-free'])
            page.click('#trend-view [data-view="overview"]')
            expect(midnight).to_be_visible()
            self.assertEqual(errors, [])

    def test_model_picker_only_changes_models_in_the_displayed_period(self):
        with TemporaryDirectory() as folder, _chromium_browser() as browser:
            rows = [_message('past', 1, 'older', 500),
                    _message('morning', 15, 'early', 80, hour=6),
                    _message('evening', 15, 'late', 30, hour=23),
                    _message('empty', 15, 'unused', 0),
                    _message('remote', 15, 'other-device', 900)]
            sources = {r['message_id']: [{'id':'local', 'name':'Local'}] for r in rows[:-1]}
            page = browser.new_page(offline=True)
            page.set_default_timeout(5000)
            page.goto(_offline_report(Path(folder), rows, [], sources).resolve().as_uri())
            page.select_option('#gdevice', 'local')
            page.click('#trend-view [data-view="models"]')
            choices = page.locator('#distribution-options label')
            page.click('#trend-visible')
            expect(choices.locator('span')).to_have_text(['early', 'late', 'older'])
            choices.filter(has_text='older').locator('input').uncheck()
            page.click('#distribution-done')
            page.click('#activity-controls [data-days="7"]')
            expect(page.locator('#trend-visible')).to_have_text('显示模型')
            page.click('#trend-visible')
            expect(choices.locator('span')).to_have_text(['early', 'late'])
            page.click('#distribution-all')
            page.click('#distribution-done')
            page.locator('#activity-chart [data-day="2024-05-15"]').press('Enter')
            page.click('#day-visible')
            expect(choices).to_have_text(['early', 'late'])
            expect(page.locator('#distribution-scope')).to_have_text('2024-05-15')
            choices.filter(has_text='late').locator('input').uncheck()
            page.click('#distribution-done')
            expect(page.locator('.day-model')).to_have_count(1)
            page.click('#day-visible')
            expect(choices).to_have_text(['early', 'late'])
            expect(choices.last.locator('input')).not_to_be_checked()
            page.click('#distribution-done')
            page.click('#activity-close')
            page.click('#activity-controls [data-days="0"]')
            expect(page.locator('#trend-visible')).to_have_text('显示模型 · 隐藏 2')
            page.locator('#activity-chart [data-day="2024-05-01"]').press('Enter')
            page.click('#day-visible')
            expect(choices).to_have_text(['older'])
            page.click('#distribution-all')
            page.click('#distribution-done')
            expect(page.locator('.day-model')).to_contain_text('older')
            page.click('#activity-close')
            expect(page.locator('#trend-visible')).to_have_text('显示模型 · 隐藏 1')
            page.click('#gdate')
            page.fill('#gfrom', '2024-05-15')
            page.fill('#gto', '2024-05-15')
            page.click('#gdate-close')
            page.click('#trend-zoom-in')
            page.locator('#activity-chart [data-hour="6"]').press('Enter')
            expect(page.locator('#day-visible')).to_have_text('显示模型')
            page.click('#day-visible')
            expect(choices).to_have_text(['early'])
            page.click('#distribution-done')
            page.click('#activity-close')
            page.click('#trend-visible')
            expect(choices.locator('span')).to_have_text(['early'])

    def test_model_hover_colors_match_stacks_and_action_is_on_its_own_line(self):
        with TemporaryDirectory() as folder, _chromium_browser() as browser:
            rows = [dict(_message('s', 10, f'model-{i}', 100*i, 'paid', mid=str(i), hour=6), cost=8-i)
                    for i in range(1, 8)]
            page = browser.new_page(offline=True)
            page.set_default_timeout(5000)
            page.goto(_offline_report(Path(folder), rows, [], {}).resolve().as_uri())
            page.click('#trend-view [data-view="models"]')
            legend = page.locator('#activity-chart .model-legend')
            expect(legend).to_be_visible()
            expect(legend.locator('[role="listitem"]')).to_have_count(6)
            expect(legend).not_to_contain_text('其他模型')
            legend.locator('[role="listitem"]').first.click()
            expect(page.locator('#activity-dialog')).to_be_hidden()
            target = page.locator('#activity-chart [data-day]').first
            tip = page.locator('#trend-tooltip')
            for width, metric, first, amount in [(1440, 'total', 'model-7', '700 Token'),
                                                 (320, 'cost', 'model-1', '¥46.66')]:
                page.set_viewport_size({'width': width, 'height': 800})
                page.select_option('#trend-metric', metric)
                page.wait_for_function('activityCanvas===trendCanvasWidth()')
                page.locator('#activity-chart').scroll_into_view_if_needed()
                expect(target).to_be_visible()
                before = target.bounding_box()
                target.hover()
                expect(tip).to_be_visible()
                expect(target.locator('title')).to_have_count(0)
                expect(tip.locator('span').first).to_have_text(first)
                expect(tip.locator('b').first).to_have_text(amount)
                expect(tip.locator('span').last).to_have_text('model-1' if metric == 'total' else 'model-7')
                expect(tip.locator('.trend-tip-rows small').first).to_have_text('25.0%')
                expect(tip.locator('i')).to_have_count(7)
                legend_rows = legend.locator('[role="listitem"]').evaluate_all('els=>new Set(els.map(el=>Math.round(el.getBoundingClientRect().top))).size')
                self.assertEqual(legend_rows, 3 if width == 320 else 2)
                if width == 1440:
                    boxes = legend.locator('[role="listitem"]').evaluate_all('els=>els.map(el=>{const r=el.getBoundingClientRect();return [r.left,r.top];})')
                    self.assertEqual(len({box[1] for box in boxes[:3]}), 1)
                    self.assertEqual(len({box[1] for box in boxes[3:]}), 1)
                    self.assertNotEqual(boxes[3][1], boxes[0][1])
                    self.assertEqual(boxes[3][0], boxes[0][0])
                    self.assertGreater(boxes[4][0], boxes[0][0])
                self.assertTrue(page.locator('.trend-axis-title').first.evaluate('''el=>{
                  const svg=el.ownerSVGElement,tick=svg.querySelector('line').nextElementSibling;
                  const scale=svg.getBoundingClientRect().width/svg.viewBox.baseVal.width;
                  return el.getBoundingClientRect().bottom<=svg.querySelector('line').getBoundingClientRect().top &&
                    (Number(tick.getAttribute('y'))-Number(el.getAttribute('y')))*scale>=12;
                }'''))
                self.assertEqual(
                    legend.locator('rect').evaluate_all('els=>els.map(el=>getComputedStyle(el).fill)'),
                    page.locator('#activity-chart rect[aria-hidden]').evaluate_all('els=>els.slice(0,6).map(el=>getComputedStyle(el).fill)'))
                self.assertTrue(legend.evaluate('''legend=>{
                  const svg=legend.ownerSVGElement;
                  return [...legend.querySelectorAll('text')].every(el=>{
                    const box=el.getBBox();
                    return box.x>=0 && box.x+box.width<=svg.viewBox.baseVal.width;
                  });
                }'''))
                self.assertTrue(legend.locator('text').first.evaluate('''el=>{
                  const svg=el.ownerSVGElement;
                  const shown=parseFloat(getComputedStyle(el).fontSize)*svg.getBoundingClientRect().width/svg.viewBox.baseVal.width;
                  return shown>=10.5 && shown<=11.5;
                }'''))
                self.assertTrue(tip.evaluate('''tip=>{
                  const bars=[...document.querySelectorAll('#activity-chart rect[aria-hidden]')];
                  const colors=[...tip.querySelectorAll('i')].map(el=>getComputedStyle(el).backgroundColor);
                  const barColors=bars.map(el=>getComputedStyle(el).fill);
                  return new Set(barColors).size===barColors.length && colors.every((color,i)=>color===barColors[i]);
                }'''))
                expect(tip.locator('.trend-tip-action')).to_have_text('点击查看模型分布')
                self.assertTrue(tip.evaluate('''tip=>{
                  const r=tip.getBoundingClientRect();
                  return r.left>=0 && r.right<=innerWidth && r.top>=0 && r.bottom<=innerHeight &&
                    tip.querySelector('.trend-tip-action').getBoundingClientRect().top >=
                    tip.querySelector('.trend-tip-rows').getBoundingClientRect().bottom;
                }'''))
                self.assertEqual(target.bounding_box(), before)
                page.mouse.move(0, 0)
                expect(tip).to_be_hidden()
                target.focus()
                expect(tip).to_be_visible()
                page.keyboard.press('Escape')
                expect(tip).to_be_hidden()
                page.click('#theme-toggle')
            page.click('#trend-zoom-in')
            hour = page.locator('#activity-chart [data-hour="6"]')
            hour.hover()
            expect(tip).to_contain_text('06:00–07:00')
            expect(tip.locator('i')).to_have_count(7)
            hour.click()
            expect(tip).to_be_hidden()
            expect(page.locator('#activity-dialog')).to_be_visible()

    def test_model_distribution_cost_ranking_groups_and_narrow_screens(self):
        with TemporaryDirectory() as folder, _chromium_browser() as browser:
            rows = [dict(_message('s', 10, f'model-{i}', i*100, 'paid', mid=str(i)), cost=8-i)
                    for i in range(1, 8)]
            rows += [_message('free', 10, 'MODEL-1', 50),
                     _message('new', 10, 'unpriced <b> & ' + 'x'*65, 5, 'unknown'),
                     dict(_message('fee', 12, 'fee-only', 0, 'paid'), cost=2)]
            page = browser.new_page(offline=True)
            page.set_default_timeout(5000)
            page.goto(_offline_report(Path(folder), rows, [], {}).resolve().as_uri())
            stats = page.locator('#activity-stats')
            expect(stats).to_contain_text('总 Token 用量')
            expect(stats).to_contain_text('2.85 K')
            expect(stats).not_to_contain_text('日均参考费用')
            expect(stats).not_to_contain_text('含无用量日期')
            expect(stats.locator('time')).to_have_text('2024/05/10')
            page.click('#trend-view [data-view="models"]')
            page.click('#trend-visible')
            legend = page.locator('#distribution-options label')
            expect(legend.locator('i')).to_have_count(8)
            first_color = page.locator('#activity-chart rect[aria-hidden]').first.get_attribute('fill')
            self.assertIn(first_color, legend.filter(has_text='model-7').locator('i').get_attribute('style'))
            expect(legend.filter(has_text='其他模型')).to_have_count(0)
            page.click('#distribution-done')
            page.select_option('#trend-metric', 'cost')
            page.click('#trend-visible')
            top = legend.filter(has_text=re.compile('model-1', re.I))
            expect(top.locator('small')).to_have_text('23.3%')
            self.assertIn(first_color, top.locator('i').get_attribute('style'))
            page.click('#distribution-done')
            expect(page.locator('#activity-chart')).to_contain_text('仅已知费用')
            expect(page.locator('#activity-chart polyline')).to_have_count(0)
            fee_only = page.locator('#activity-chart [data-day="2024-05-12"]')
            expect(fee_only).to_have_attribute('aria-label', re.compile('fee-only：¥13.33'))
            fee_only.press('Enter')
            expect(page.locator('.day-model')).to_contain_text('fee-only')
            expect(page.locator('.day-model')).to_contain_text('¥13.33')
            page.click('#activity-close')
            page.click('#theme-toggle')
            for width in (1440, 1151, 901, 601, 390, 320):
                page.set_viewport_size({'width': width, 'height': 800})
                page.click('#trend-view [data-view="overview"]')
                page.wait_for_function('activityCanvas===trendCanvasWidth()')
                expect(page.locator('#activity-chart .model-legend')).to_have_count(0)
                expect(page.locator('#activity-chart .overview-legend [role="listitem"]')).to_have_count(2)
                self.assertTrue(page.locator('#activity-chart .trend-axis-title').nth(1).evaluate('''el=>{
                  const ticks=[...el.ownerSVGElement.querySelectorAll('.trend-axis-tick')];
                  const right=ticks.find(tick=>tick.getAttribute('text-anchor')!=='end');
                  return el.getAttribute('x')===right.getAttribute('x') && el.getAttribute('text-anchor')!=='end';
                }'''))
                page.locator('#activity-chart .overview-legend [role="listitem"]').first.click()
                expect(page.locator('#activity-dialog')).to_be_hidden()

                def plot_bounds():
                    return page.evaluate('''() => {
                      const card=document.querySelector('.activity-card');
                      return [card, ...card.querySelectorAll('#activity-chart svg, #activity-chart [data-day]')].map(el=>{
                        const r=el.getBoundingClientRect();
                        return [r.left, r.top+scrollY, r.width, r.height];
                      });
                    }''')

                before = plot_bounds()
                page.click('#trend-view [data-view="models"]')
                expect(page.locator('#activity-chart .model-legend [role="listitem"]')).to_have_count(6)
                self.assertEqual(plot_bounds(), before, width)
                page.select_option('#trend-metric', 'total')
                self.assertEqual(plot_bounds(), before, width)
                page.select_option('#trend-metric', 'cost')
                self.assertTrue(page.locator('body').evaluate('e=>e.scrollWidth<=window.innerWidth+1'))
                page.locator('#activity-chart [data-day="2024-05-10"]').press('Enter')
                expect(page.locator('#day-metric')).to_have_value('cost')
                expect(page.locator('.day-model')).to_have_count(8)
                expect(page.locator('.day-model').first).to_contain_text('¥46.66')
                expect(page.locator('.day-model').first).to_contain_text('25.0%')
                expect(page.locator('.day-model').last).to_contain_text('缺价')
                expect(page.locator('.day-model').last.locator('b')).to_have_count(1)
                for selector in ('#activity-dialog', '.day-models'):
                    self.assertTrue(page.locator(selector).evaluate('e=>e.scrollWidth<=e.clientWidth+1'), (selector,width))
                page.click('#activity-close')
            page.locator('#activity-chart [data-day="2024-05-11"]').press('Enter')
            expect(page.locator('#activity-day-detail')).to_contain_text('暂无模型用量')
            expect(page.locator('#day-visible')).to_be_disabled()
            page.click('#activity-close')
            page.click('#heatmap-controls [data-view="calendar"]')
            page.locator('#activity-heatmap [data-day="2024-05-10"]').press('Enter')
            expect(page.locator('#activity-view [data-view="sessions"]')).to_have_attribute('aria-pressed','true')
            page.click('#activity-view [data-view="models"]')
            expect(page.locator('.day-model')).to_have_count(8)

    def test_offline_missing_price_messages_csv_and_restore(self):
        with _drilldown_page() as page:
            summary = page.locator('details#message-details > summary')
            summary.press('Enter')
            search, rows = page.get_by_label('搜索消息'), page.locator('#tab tbody tr')
            time_header = page.locator('#tab th[data-k="t"]')
            search.fill('freight')
            expect(page.locator('#count')).to_contain_text('104 条')
            time_header.press('Enter')
            expect(time_header).to_have_attribute('aria-sort', 'ascending')
            page.locator('#page-next').press('Enter')
            expect(rows).to_have_count(4)
            message_view = page.locator('#tab tbody, #page-label')
            before = message_view.all_inner_texts()
            totals = page.locator('.k-value').all_inner_texts()
            summary.press('Enter')

            missing, clear = page.locator('button#missing-details'), page.locator('#message-scope-clear')
            expect(missing).to_have_accessible_name(re.compile(r'104\s*条缺价未计入'))
            missing.press('Enter')
            expect(clear).to_be_focused()
            expect(page.locator('#message-prices')).to_be_hidden()  # Offline: no price management.
            expect(search).to_have_value('')
            expect(page.locator('#count')).to_contain_text('104 条')
            self.assertEqual(page.locator('.k-value').all_inner_texts(), totals)

            search.fill('batch-')  # Even with matching text, free, priced and off-device rows stay out.
            expect(page.locator('#count')).to_contain_text('103 条')
            expect(rows.first.get_by_role('cell', name='unpriced / freight', exact=True)).to_be_visible()
            tokens = page.locator('#tab th[data-k="tot"]')
            tokens.press('Enter')
            if tokens.get_attribute('aria-sort') != 'ascending':
                tokens.press('Enter')
            page.locator('#page-next').press('Enter')
            expect(rows).to_have_text([re.compile(str(n)) for n in (101, 102, 103)])
            self.assertEqual([r['消息ID'] for r in _export_messages(page)], [f'batch-{n:03}' for n in range(1, 104)])

            # Replacing a drill must not replace the saved search, sort, or page with the drill's own.
            page.locator('#page-prev').press('Enter')
            _enter_flight_scope(page, page.locator('#activity-stats').get_by_role('button', name=re.compile('最高用量日')))
            expect(rows).to_have_count(2)
            clear.press('Enter')
            expect(clear).to_be_hidden()
            expect(search).to_have_value('freight')
            expect(time_header).to_have_attribute('aria-sort', 'ascending')
            self.assertEqual(message_view.all_inner_texts(), before)

            missing.press('Enter')
            expect(clear).to_be_focused()
            page.reload()
            if not search.is_visible():
                summary.press('Enter')
            expect(clear).to_be_hidden()
            expect(page.locator('#gdevice')).to_have_value('dock')
            search.fill('batch-free')
            expect(rows).to_have_text([re.compile(r'¥0\.00')])

    def test_offline_project_filter_and_period_drilldown(self):
        with TemporaryDirectory() as folder, _chromium_browser() as browser, browser.new_context(offline=True) as context:
            page = context.new_page()
            page.goto(_project_report(Path(folder)).resolve().as_uri())
            page.locator('#gdate').click()
            page.locator('[data-date-range="7"]').click()
            page.locator('#gdate-close').click()
            page.locator('#gprovider').click()
            provider = page.locator('#gprovider-options').get_by_label('demo', exact=True)
            provider.check()
            page.locator('#gprovider-close').click()
            for heading in ('项目用量', '模型用量', '会话用量', '消息明细'):
                page.locator('summary').filter(has_text=heading).click()

            messages = page.locator('#tab tbody tr')
            baseline = messages.all_inner_texts()
            self.assertEqual(len(baseline), 3)
            projects = page.locator('#ptab tbody button')
            alpha = projects.filter(has_text='/alpha/app')
            expect(projects.filter(has_text='/beta/app')).to_be_visible()
            alpha.click()
            clear = page.locator('#gproject-clear')
            expect(clear).to_be_visible()
            chart = page.locator('#activity-chart')
            expect(chart.get_by_role('button', name=re.compile(r'2024-05-14\D+73 token\b'))).to_be_visible()
            for table, value in (('mtab', 'active'), ('stab', 'Alpha rollout'), ('tab', 'Alpha rollout')):
                expect(page.locator(f'#{table} tbody tr')).to_have_text([re.compile(value)])
            expect(page.locator('#currenttab').get_by_text('Local scratchpad', exact=True)).to_be_visible()
            self.assertEqual([(r['消息ID'], r['项目']) for r in _export_messages(page)], [('alpha-14-demo', '/alpha/app')])

            clear.click()
            self.assertCountEqual(messages.all_inner_texts(), baseline)
            self.assertEqual([page.locator(k).input_value() for k in ('#gfrom', '#gto')], ['2024-05-08', '2024-05-14'])
            self.assertTrue(provider.is_checked())
            projects.filter(has_text='未知项目').click()
            expect(messages).to_have_text([re.compile('No recorded path')])
            clear.click()

            alpha.click()
            main_view = page.locator('#gdate, #gprovider, #gmodel, #gproject-clear, #tab tbody')
            before_drill = main_view.all_inner_texts()
            page.locator('#compare-previous').check()
            expect(page.locator('#period-comparison')).to_contain_text('本期 73 / 上期 37')
            breakdown = page.locator('details#period-breakdown')
            breakdown.locator(':scope > summary').click()
            sessions = page.locator('#change-sessions')
            expect(sessions).to_be_hidden()
            breakdown.locator('button[data-change-model]').filter(has_text='demo / retired').click()
            expect(sessions).to_be_visible()
            expect(sessions.get_by_role('columnheader')).to_contain_text(['本期', '上期', '差额'])
            # The only contribution is Alpha's prior session, not Beta's much larger decline.
            expect(sessions.get_by_role('cell')).to_have_text([
                re.compile('Alpha prototype'), '0', '37', re.compile(r'^[−-]37$')])
            self.assertEqual(main_view.all_inner_texts(), before_drill)

    def test_offline_responsive_layout_and_keyboard_flow(self):
        with TemporaryDirectory() as folder, _chromium_browser() as browser, \
                patch.dict(os.environ, HOME=folder), browser.new_context(offline=True) as context:
            page = context.new_page()
            long_name = 'sampleworkstation' * 20  # No convenient line breaks.
            project = f'/example/{long_name}/app'
            report = _project_report(Path(folder), beta_project=project, device_name=long_name)
            fragment = '#offline-layout-test'
            page.goto(report.resolve().as_uri() + fragment)
            expect(page.locator('#readonly-banner')).to_be_visible()
            expect(page.locator('#activity-summary')).to_be_empty()  # Hourly totals are already in the overview.
            missing = page.locator('[aria-describedby], [aria-labelledby], [aria-controls]').evaluate_all('''els =>
                els.flatMap(el => ['aria-describedby', 'aria-labelledby', 'aria-controls'].flatMap(attr =>
                    (el.getAttribute(attr) || '').split(/\\s+/).filter(id => id && !document.getElementById(id))))''')
            self.assertEqual(missing, [], 'controls must not reference removed explanations')
            scope_note = page.locator('#local-scope-note')
            expect(scope_note).to_be_hidden()
            filters = [page.locator('#' + key) for key in ('gdate', 'gdevice', 'gprovider', 'gmodel')]
            date, device = filters[:2]
            device.select_option('beta-device')
            expect(scope_note).to_be_visible()
            date.press('Enter')
            page.locator('[data-date-range="7"]').click()
            page.locator('#gdate-close').click()
            page.locator('#compare-previous').check()

            tables = ['ptab', 'mtab', 'stab', 'tab', 'currenttab']
            summaries = {key: page.locator(f'details:has(#{key}) > summary') for key in tables}
            for key in ('ptab', 'tab'):
                if not page.locator('#' + key).is_visible():
                    summaries[key].press('Enter')
            page.locator('#ptab tbody button').press('Enter')  # Select the long path by keyboard.
            chip = page.locator('#gproject-clear')
            expect(chip).to_be_focused()

            for width, columns in ((1440, 4), (375, 2)):
                with self.subTest(width=width):
                    page.set_viewport_size({'width': width, 'height': 900})
                    boxes = [control.bounding_box() for control in filters]
                    title, copy = [page.locator(sel).bounding_box() for sel in ('#totals-title', '#copy-usage-summary')]
                    self.assertAlmostEqual(title['y'] + title['height']/2, copy['y'] + copy['height']/2, delta=2)
                    if columns == 4:
                        plots = [page.locator(sel).bounding_box() for sel in ('#activity-chart', '#activity-heatmap')]
                        self.assertAlmostEqual(plots[0]['y'], plots[1]['y'], delta=2)
                    for i, box in enumerate(boxes):
                        if i % columns:
                            left = boxes[i - 1]
                            self.assertAlmostEqual(box['y'], left['y'], delta=2)
                            self.assertLessEqual(left['x'] + left['width'], box['x'] + 1)
                        if columns == 4:
                            self.assertAlmostEqual(box['height'], boxes[0]['height'], delta=2)
                    if columns == 2:
                        self.assertLessEqual(boxes[0]['y'] + boxes[0]['height'], boxes[2]['y'] + 1)
                    for box in [*boxes, chip.bounding_box()]:
                        self.assertGreaterEqual(box['x'], -1)
                        self.assertLessEqual(box['x'] + box['width'], width + 1)
                    self.assertLessEqual(page.evaluate('''Math.max(document.body.scrollWidth,
                        document.documentElement.scrollWidth) - document.documentElement.clientWidth'''), 1)

            # The fixture's original-cost KPI is recognizable without relying on card classes or captions.
            kpi = page.get_by_text(re.compile(r'^\$\s*[\d.,]+$'))
            order = ['period-comparison', 'period-breakdown', *tables]
            self.assertEqual(kpi.locator('xpath=following::*[@id]').evaluate_all(
                '(nodes, ids) => nodes.map(n => n.id).filter(id => ids.includes(id))', order), order)
            landmarks = [kpi, page.locator('#period-comparison'), page.locator('#period-breakdown'), *summaries.values()]
            tops = []
            for landmark in landmarks:
                expect(landmark).to_be_visible()
                tops.append(landmark.bounding_box()['y'])
            self.assertTrue(all(a < b for a, b in zip(tops, tops[1:])), tops)

            # Reaching the far edge of a wide table must not pan the page.
            last_header = page.locator('#tab th[data-k]').last
            last_header.focus()
            expect(last_header).to_be_in_viewport()
            self.assertEqual(page.evaluate('window.scrollX'), 0)

            local = page.locator('details#local-sessions')
            if local.evaluate('panel => panel.open'):
                local.locator(':scope > summary').press('Enter')
            expect(page.locator('#currenttab')).to_be_hidden()
            triggers = page.locator('#gdate, #gprovider, #gmodel, #gproject-clear')
            before_jump = triggers.all_inner_texts()
            page.locator('button#view-local').press('Enter')
            heading = page.locator('#local-sessions[open] > summary')
            expect(heading).to_be_focused()
            expect(heading).to_be_in_viewport()
            self.assertEqual(page.evaluate('location.hash'), fragment)
            self.assertEqual(triggers.all_inner_texts(), before_jump)
            expect(device).to_have_value('beta-device')
            expect(page.locator('#compare-previous')).to_be_checked()

            chip.press('Enter')
            expect(date).to_be_focused()
            for control in filters[1:]:
                page.keyboard.press('Tab')
                expect(control).to_be_focused()
            page.locator('#greset').click()
            expect(scope_note).to_be_hidden()

    def test_offline_theme_and_favorites_without_storage(self):
        with TemporaryDirectory() as folder, _chromium_browser() as browser, \
                browser.new_context(offline=True, viewport={'width': 360, 'height': 800}) as context:
            page = context.new_page()
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.add_init_script("""for(const key of ['localStorage','sessionStorage']){
              Object.defineProperty(window,key,{get(){throw Error('storage denied')}});
            }""")
            page.goto(_project_report(Path(folder), device_name='示例设备').as_uri())
            heat = page.locator('#activity-heatmap rect').first
            initial = heat.evaluate('el=>getComputedStyle(el).fill')
            page.click('#theme-toggle')
            self.assertNotEqual(heat.evaluate('el=>getComputedStyle(el).fill'), initial)
            page.select_option('#gdevice','beta-device')
            page.click('#view-options summary')
            page.click('#favorite-save')
            page.fill('#confirm-input','仅一台设备')
            page.click('#confirm-accept')
            page.click('#greset')
            expect(page.locator('#gdevice')).to_have_value('')
            page.click('#favorite-load')
            expect(page.locator('#gdevice')).to_have_value('beta-device')
            page.click('#favorite-remove')
            expect(page.locator('#favorite-load')).to_be_disabled()
            self.assertEqual(errors, [])

    def test_offline_copy_usage_summary(self):
        with TemporaryDirectory() as folder, _chromium_browser() as browser, \
                patch.dict(os.environ, HOME=folder), browser.new_context(offline=True) as context:
            page = context.new_page()
            page.add_init_script("""
                document.execCommand = () => false; // Disarm legacy clipboard writes too.
                Object.defineProperty(navigator, 'clipboard', {value: {
                    async writeText(text) {
                        if (window.denyTestCopy) throw new DOMException('Denied', 'NotAllowedError');
                        window.lastTestCopy = text;
                    }
                }});
            """)
            page.goto(_project_report(Path(folder)).resolve().as_uri())
            page.locator('#gdate').click()
            page.locator('[data-date-range="7"]').click()
            page.locator('#gdate-close').click()
            page.locator('#gprovider').click()
            provider = page.locator('#gprovider-options').get_by_label('demo', exact=True)
            provider.check()
            page.locator('#gprovider-close').click()
            page.locator('summary').filter(has_text='项目用量').click()
            page.locator('#ptab tbody button').filter(has_text='/alpha/app').click()

            # Neither the empty search results nor the zoomed chart shows Alpha's midnight message.
            page.locator('summary').filter(has_text='消息明细').click()
            search = page.get_by_label('搜索消息')
            search.fill('no-matching-message')
            expect(page.locator('#tab tbody tr')).to_have_count(0)
            usage_bar = page.locator('#activity-chart').get_by_role('button', name=re.compile(r'\b73\s+token\b', re.I))
            expect(usage_bar).to_be_visible()
            page.locator('#trend-zoom-in').click()
            expect(usage_bar).to_have_count(0)
            view = page.locator('#gdate, #gprovider, #gproject-clear, #activity-chart, #count, #tab tbody')
            before_copy = view.all_inner_texts()

            copy = page.get_by_role('button', name='复制用量摘要', exact=True)
            expect(copy).to_have_accessible_description(re.compile('不含名称、路径或 ID'))
            dialog = page.locator('dialog#summary-copy-dialog')

            def copied_text():
                copy.click()
                expect(page.locator('#summary-copy-status')).to_contain_text('已复制')
                expect(dialog).to_be_hidden()
                return page.evaluate('window.lastTestCopy')

            summary = copied_text()
            self.assertNotIn('上期', summary)
            compare = page.get_by_label('对比上期')
            compare.check()
            compared = copied_text()
            for text in (summary, compared):
                for date in ('2024-05-08', '2024-05-14'):
                    self.assertIn(date, text)
                for metric in (r'(?i)token\D*73(?!\d)', r'消息\D*1(?!\d)',
                               r'参考费用\D*0(?:\.0+)?(?![\d.])', r'缺价\D*0(?!\d)'):
                    self.assertRegex(text, metric)
                self.assertNotRegex(text, r'(?i)alpha|beta|draft|demo|active|retired|来源未知|unknown|<[^>]+>')
            for date in ('2024-05-01', '2024-05-07'):
                self.assertIn(date, compared)
            self.assertRegex(compared, r'(?:[+＋]|增长|增加)\s*36(?!\d)')  # 73 this week, 37 last week

            page.evaluate('window.denyTestCopy = true')
            copy.press('Enter')
            expect(dialog).to_be_visible()
            text = dialog.locator('textarea#summary-copy-text[readonly]')
            expect(text).to_have_value(compared)
            expect(text).to_be_focused()
            self.assertTrue(text.evaluate('el => el.selectionStart === 0 && el.selectionEnd === el.value.length'))
            dialog.locator('#summary-copy-close').press('Enter')  # No native copy shortcut.
            expect(dialog).to_be_hidden()
            self.assertEqual(view.all_inner_texts(), before_copy)
            expect(provider).to_be_checked()
            expect(compare).to_be_checked()
            expect(search).to_have_value('no-matching-message')

            end = page.locator('#gto')
            page.locator('#gdate').click()
            end.fill('2024-05-07')  # Reversed.
            expect(copy).to_be_disabled()
            end.fill('')  # Valid again, but no complete period to compare.
            page.locator('#gdate-close').click()
            page.evaluate('window.denyTestCopy = false')
            self.assertNotIn('上期', copied_text())
            page.locator('#gdate').click()
            end.fill('2024-05-13')  # Valid, but no scoped messages.
            page.locator('#gdate-close').click()
            expect(copy).to_be_disabled()

    def test_settings_refresh_and_maintenance(self):
        fixture = test_sync.SyncTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.addCleanup(fixture.tearDown)
        home, ledger = fixture.home, fixture.ledger
        exchange = TemporaryDirectory()
        self.addCleanup(exchange.cleanup)
        core.atomic_json(home/'menu-config.json', {'device_name': 'local', 'check_updates': False})
        core.store([fixture.row, dict(fixture.row, message_id='m2', provider='q', model='other'),
                    dict(fixture.row, message_id='m3', provider='q', model='model')], ledger)
        historical_title = 'Model, "quoted"\nline'
        with closing(sqlite3.connect(ledger)) as db, db:
            dashboard.metadata_schema(db)
            db.execute('INSERT INTO session_meta(session_id,title,project) VALUES (?,?,?)', ('s', historical_title, '/project'))
        page_path = home/'reports'/'report.html'
        fake_sessions = [{'id': 'ses_local', 'title': 'old title', 'location': {'directory': str(home)}}]
        local_row = {'会话ID': 'ses_local', '会话标题': 'old title', '目录': str(home), '模型': 'p/model',
                     '总token': 7, '已记录花费CNY': 0, '状态': '未归档', '最近更新北京时间': '1970-01-01 08:00'}
        dashboard.render(ledger, page_path, local_sessions=[local_row])
        def fake_api(method, path, body=None):
            if method == 'patch':
                fake_sessions[0]['title'] = body['title']
                return {}
            if method == 'delete':
                fake_sessions.clear()
                return {}
            raise AssertionError(f'unexpected session API call: {method} {path}')
        with patch.object(core, 'DEFAULT_LEDGER', ledger), patch('opencode_usage.menu.identity', return_value='local'), patch('opencode_usage.menu.prompt', side_effect=['v', '0']), patch('opencode_usage.actions.view_report') as view, patch('opencode_usage.sessions.list_sessions', side_effect=lambda: list(fake_sessions)), patch('opencode_usage.sessions.active_ids', return_value=set()), patch('opencode_usage.sessions.api', side_effect=fake_api):
            menu._main()
            callbacks = view.call_args.kwargs
            url = report_server.start(page_path, **callbacks)
            with _chromium_browser() as browser:
                page = browser.new_page(viewport={'width': 1440, 'height': 900})
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.goto(url)
                expect(page.locator('#currenttab [data-action="rename"]')).to_be_visible()
                expect(page.locator('#manage-status')).to_be_empty()
                self.assertTrue(page.locator('#readonly-banner').is_hidden())
                self.assertIn('old title', page.locator('#currenttab tbody').inner_text())
                filter_boxes = [page.locator(selector).bounding_box() for selector in ('#gdate', '#gdevice', '#gprovider', '#gmodel')]
                filter_centers = [box['y'] + box['height'] / 2 for box in filter_boxes]
                for center in filter_centers[1:]:
                    self.assertAlmostEqual(center, filter_centers[0], delta=2, msg='overview filters should share one row')
                page.locator('#gprovider').click()
                page.locator('#gprovider-search').fill('q')
                self.assertIn('找到 1 个供应商', page.locator('#gprovider-result').inner_text())
                self.assertTrue(page.locator('#gprovider-options label').filter(has_text='p').locator('input').is_hidden())
                page.locator('#gprovider-search-clear').click()
                self.assertIn('共 2 个供应商', page.locator('#gprovider-result').inner_text())
                page.locator('#gprovider-close').click()
                page.locator('#gprovider').click()
                page.locator('#gprovider-dialog').wait_for(state='visible')
                page.locator('#gprovider-options label').filter(has_text='p').locator('input').check()
                page.locator('#gprovider-options label').filter(has_text='q').locator('input').check()
                self.assertEqual(page.evaluate('DATA.rows.length'), 3)
                self.assertIn('已选 2 个供应商', page.locator('#gprovider').inner_text())
                page.locator('#gprovider-close').click()
                page.locator('#gmodel').click()
                page.locator('#gmodel-options label').filter(has_text='model').locator('input').check()
                self.assertEqual(page.evaluate('DATA.rows.length'), 2)
                self.assertTrue(page.evaluate("DATA.rows.every(r=>r.model==='model')"))
                page.keyboard.press('Escape')
                page.locator('#greset').click()
                self.assertEqual(page.evaluate('DATA.rows.length'), 3)
                self.assertIn('全部供应商', page.locator('#gprovider').inner_text())
                self.assertIn('全部模型', page.locator('#gmodel').inner_text())
                page.locator('summary').filter(has_text='模型用量').click()
                total_header = page.locator('#mtab th[data-k="total"]')
                total_header.focus()
                page.keyboard.press('Enter')
                self.assertEqual(total_header.get_attribute('aria-sort'), 'ascending')
                page.locator('summary').filter(has_text='消息明细').click()
                expect(page.locator('#message-prices')).to_be_hidden()
                page.locator('#gprovider').click()
                page.locator('#gprovider-options label').filter(has_text='p').locator('input').check()
                page.locator('#gprovider-close').click()
                page.get_by_label('搜索消息').fill('model')
                self.assertIn('1 条', page.locator('#count').inner_text())
                with page.expect_download() as download_info:
                    page.locator('#export-filtered').click()
                download = download_info.value
                raw = Path(download.path()).read_bytes()
                self.assertTrue(raw.startswith(b'\xef\xbb\xbf'))
                exported = list(csv.reader(io.StringIO(raw.decode('utf-8-sig'))))
                self.assertEqual(exported[0][0], '消息ID')
                self.assertEqual(len(exported), 2)
                self.assertEqual(exported[1][5], historical_title)
                self.assertEqual(exported[1][7], 'p')
                self.assertIn('已导出 1 条消息', page.locator('#export-status').inner_text())
                page.get_by_label('搜索消息').fill('')
                page.locator('#greset').click()
                self.assertEqual(page.evaluate('managedSessions.map(session=>session.id)'), ['ses_local'])
                self.assertEqual(page.evaluate("DATA.current_sessions.map(row=>row['会话ID'])"), ['ses_local'])
                self.assertEqual(page.locator('#currenttab [data-session-action][data-action="rename"]').count(), 1, page.locator('#currenttab tbody').inner_html() + str(page.evaluate('manageReady')) + str(page.evaluate('selectingSessions')))
                page.once('dialog', lambda dialog: dialog.accept('renamed'))
                page.locator('#currenttab [data-session-action][data-action="rename"]').click()
                page.wait_for_function("DATA.current_sessions[0]['会话标题']==='renamed'")
                self.assertEqual(page.evaluate("ORIGINAL.current_sessions[0]['会话标题']"), 'renamed')
                page.locator('#manage-delete').click()
                page.locator('#currenttab input[data-index]').check()
                page.locator('#manage-confirm').click()
                page.locator('#confirm-input').fill('DELETE')
                page.locator('#confirm-accept').click()
                page.wait_for_function('DATA.current_sessions.length===0')
                page.locator('#gprovider').click()
                page.locator('#gprovider-options label').filter(has_text='p').locator('input').check()
                page.locator('#gprovider-close').click()
                self.assertEqual(page.evaluate('ORIGINAL.current_sessions.length'), 0)
                self.assertEqual(page.evaluate('DATA.current_sessions.length'), 0)
                page.locator('#greset').click()
                page.locator('#gprovider').click()
                page.locator('#gprovider-mode').select_option('exclude')
                page.locator('#gprovider-options label').filter(has_text='p').locator('input').check()
                self.assertEqual(page.evaluate('DATA.rows.length'), 2)
                self.assertTrue(page.evaluate("DATA.rows.every(r=>r.prov!=='p')"))
                self.assertIn('排除 1 个供应商', page.locator('#gprovider').inner_text())
                page.locator('#gprovider-close').click()
                page.locator('#greset').click()
                page.locator('#gdate').click()
                page.locator('#gdate-dialog').wait_for(state='visible')
                page.locator('[data-date-range="7"]').click()
                self.assertEqual(page.locator('#gfrom').input_value(), '1969-12-26')
                self.assertEqual(page.locator('[data-date-range="7"]').get_attribute('aria-pressed'), 'true')
                self.assertIn('近 7 天', page.locator('#gdate span').inner_text())
                page.locator('#gfrom').fill('1970-01-02')
                page.locator('#gto').fill('1970-01-01')
                page.locator('#date-error').wait_for(state='visible')
                self.assertIn('日期范围无效', page.locator('#filter-empty-title').inner_text())
                page.locator('#gdate-close').click()
                page.locator('#empty-reset').click()
                page.locator('#gprovider').click()
                page.locator('#gprovider-options label').filter(has_text='p').locator('input').check()
                page.locator('#gprovider-close').click()
                page.reload()
                expect(page.locator('#gprovider-options').get_by_label('p', exact=True)).to_be_checked()
                self.assertEqual(page.evaluate('DATA.rows.length'), 1)
                page.locator('#greset').click()
                page.set_viewport_size({'width': 390, 'height': 900})
                page.locator('#gmodel').click()
                dialog_box = page.locator('#gmodel-dialog').bounding_box()
                self.assertGreaterEqual(dialog_box['x'], 0)
                self.assertLessEqual(dialog_box['x'] + dialog_box['width'], 390)
                self.assertEqual(page.locator('#gmodel-options label').first.evaluate("element=>getComputedStyle(element).whiteSpace"), 'normal')
                page.locator('#gmodel-close').click()
                page.set_viewport_size({'width': 1440, 'height': 900})
                page.locator('#missing-details').press('Enter')
                expect(page.locator('#settings-dialog')).to_be_hidden()  # Drilling alone does not open settings.
                prices = page.locator('button#message-prices')
                expect(prices).to_have_accessible_name(re.compile('模型价格'))
                reads = []  # The missing-price shortcut bypasses settings.
                page.on('response', lambda r: reads.append('settings ready') if r.url.endswith('/settings-get') else None)
                page.on('request', lambda r: reads.append('load prices') if r.url.endswith('/prices-get') else None)
                with page.expect_response(lambda r: r.url.endswith('/prices-get')) as loaded:
                    prices.press('Enter')
                self.assertTrue(loaded.value.ok)
                self.assertEqual(reads, ['load prices'])
                expect(page.locator('#price-unpriced')).to_have_attribute('aria-pressed', 'true')
                expect(page.locator('#price-rules')).to_be_visible()
                expect(page.locator('#settings-dialog')).to_be_hidden()
                page.click('#prices-close')
                page.click('#settings-open')
                page.wait_for_function("!document.querySelector('#settings-save').disabled")
                page.locator('#settings-dialog summary').get_by_text('同步设置').click()
                page.locator('#settings-dialog summary').get_by_text('数据与维护').click()
                shared = home/'shared-prices.json'
                core.atomic_json(shared, [])
                page.locator('#active-price-file').fill(str(shared))
                page.locator('#price-file-save').click()
                page.locator('.group-status').get_by_text('价格文件设置已保存', exact=False).wait_for()
                self.assertEqual(callbacks['settings']('settings-get', {})['active_price_file'], str(shared.resolve()))
                shared.unlink()
                page.locator('#active-price-file').fill('')
                page.once('dialog', lambda dialog: dialog.accept())
                page.locator('#price-file-save').click()
                page.wait_for_function("!document.querySelector('#price-file-save').disabled")
                self.assertEqual(callbacks['settings']('settings-get', {})['active_price_file'], '')
                export_dir = home/'web-exports'
                export_dir.mkdir()
                self.assertFalse(page.locator('#sync-compress').is_checked())
                self.assertTrue(page.locator('#export-compress').is_checked())
                self.assertFalse(page.locator('#backup-compress').is_checked())
                self.assertIn('旧版 OCU 无法恢复压缩备份', page.locator('#backup-compress-note').inner_text())
                self.assertFalse(page.locator('#export-keep-latest').is_checked())
                page.locator('#export-dir').fill(str(export_dir))
                page.locator('#export-keep-latest').check()
                page.locator('#export-dir-save').click()
                page.locator('.group-status').get_by_text('本地快照导出设置已保存', exact=False).wait_for()
                self.assertIs(callbacks['settings']('settings-get', {})['keep_latest_custom_export'], True)
                page.locator('#snapshot-metadata').uncheck()
                page.locator('#export-snapshot').click()
                page.locator('.group-status').get_by_text('仅用量快照', exact=False).wait_for()
                snapshot, = export_dir.glob('*.json.gz')
                self.assertEqual(core.read_snapshot(snapshot)['sessions'], [])
                for width in (1440, 390):
                    page.set_viewport_size({'width': width, 'height': 900})
                    for field, button in (('#device-name', '#device-save'), ('#source-path', '#source-save'), ('#settings-rate', '#settings-save'), ('#workspace-path', '#open-workspace'), ('#workspace-path', '#migrate-workspace')):
                        field_box = page.locator(field).bounding_box()
                        button_box = page.locator(button).bounding_box()
                        self.assertAlmostEqual(field_box['y'] + field_box['height']/2, button_box['y'] + button_box['height']/2, delta=2, msg=f'{width}: {field} {field_box} {button_box}')
                        self.assertLessEqual(button_box['x'] + button_box['width'], width)
                page.set_viewport_size({'width': 1440, 'height': 900})
                self.assertEqual(page.locator('#workspace-path').input_value(), str(home.resolve()))
                self.assertEqual(page.locator('#device-save').inner_text(), '更新设备')
                self.assertEqual(page.locator('#source-save').inner_text(), '更新数据源')
                self.assertEqual(page.locator('#settings-save').inner_text(), '更新报告设置')
                self.assertEqual(page.locator('#sync-save').inner_text(), '更新同步设置')
                with patch('opencode_usage.actions.open_directory', return_value=True) as opener:
                    page.locator('#open-workspace').click()
                    page.locator('.group-status').get_by_text('已打开工作目录', exact=False).wait_for()
                    opener.assert_called_once_with(home)
                page.locator('#settings-timezone').fill('9')
                page.locator('#settings-rate').fill('7')
                page.locator('#settings-dialog summary').get_by_text('历史汇率').click()
                page.fill('#fx-history', '2024-01-01 7.1')
                page.locator('#backup-compress').check()
                page.locator('#settings-save').click()
                page.locator('.group-status').get_by_text('已更新', exact=False).wait_for()
                settings = callbacks['settings']('settings-get', {})
                self.assertEqual(settings['timezone_offset'], 9)
                self.assertEqual(settings['fx_history'], {'2024-01-01':7.1})
                self.assertIs(settings['compress_backups'], False)
                page.locator('#backup-settings-save').click()
                page.locator('.group-status').get_by_text('台账备份设置已保存', exact=False).wait_for()
                self.assertIs(callbacks['settings']('settings-get', {})['compress_backups'], True)
                page.click('#settings-close')
                page.click('#nav-backups')
                expect(page.locator('#backup-info')).to_contain_text('共')
                page.click('#snapshot-ledger')
                expect(page.locator('#backup-info')).to_contain_text('备份已保存')
                page.click('#backups-dialog [data-close-dialog]')
                page.click('#settings-open')
                page.wait_for_function("!document.querySelector('#settings-save').disabled")
                page.locator('[data-action="export-csv"]').click()
                page.locator('.group-status').get_by_text('CSV 已导出', exact=False).wait_for()
                self.assertTrue((home/'reports'/'total.csv').is_file())
                page.locator('#sync-exchange').fill(exchange.name)
                page.locator('#sync-compress').check()
                page.locator('#sync-save').click()
                page.locator('.group-status').get_by_text('同步设置已保存', exact=False).wait_for()
                page.locator('#sync-compress').uncheck()
                page.locator('#export-compress').uncheck()
                page.locator('#backup-compress').uncheck()
                page.locator('#settings-close').click()
                page.locator('#settings-open').click()
                page.wait_for_function("!document.querySelector('#settings-save').disabled")
                self.assertTrue(page.locator('#sync-compress').is_checked())
                self.assertTrue(page.locator('#export-compress').is_checked())
                self.assertTrue(page.locator('#backup-compress').is_checked())
                with patch('opencode_usage.report_server.choose_snapshot', return_value=str(snapshot)) as picker:
                    page.locator('#import-snapshot').click()
                    page.locator('#confirm-dialog').wait_for(state='visible')
                    page.locator('#confirm-accept').click()
                    page.locator('.group-status').get_by_text('导入完成', exact=False).wait_for()
                    picker.assert_called_once()
                    self.assertTrue(snapshot.exists())
                with patch('opencode_usage.menu.update.check', return_value='发现新版本 99.0.0'), \
                     patch('opencode_usage.menu.update.install', return_value=True) as install:
                    page.locator('#install-update').click()
                    page.locator('#confirm-dialog').wait_for(state='visible')
                    self.assertTrue(page.locator('#confirm-input').is_hidden())
                    page.locator('#confirm-cancel').click()
                    install.assert_not_called()
                    page.locator('#install-update').click()
                    page.locator('#confirm-accept').click()
                    page.locator('.group-status').get_by_text('重新运行', exact=False).wait_for()
                    install.assert_called_once_with(home)
                    self.assertFalse(callbacks['active']())
                readonly = browser.new_page(viewport={'width': 390, 'height': 900})
                readonly.on('pageerror', lambda error: errors.append(str(error)))
                readonly.goto(page_path.resolve().as_uri())
                readonly.locator('#readonly-banner').wait_for(state='visible')
                self.assertTrue(readonly.locator('#refresh-report').is_disabled())
                self.assertTrue(readonly.locator('#settings-open').is_disabled())
                expect(readonly.locator('#dashboard-nav button:visible')).to_have_count(3)
                readonly.get_by_label('对比上期').check()
                readonly.locator('#gdate').click()
                readonly.locator('[data-date-range="7"]').click()
                readonly.locator('#gdate-close').click()
                comparison = readonly.locator('#period-comparison')
                self.assertIn('Token 增量最大的模型', comparison.inner_text())
                self.assertIn('上期无匹配记录', comparison.inner_text())
                readonly.reload()
                self.assertTrue(readonly.get_by_label('对比上期').is_checked())
                readonly.locator('#greset').click()
                self.assertTrue(comparison.is_hidden())
                readonly.locator('#gprovider').click()
                readonly.locator('#gprovider-options label').filter(has_text='p').locator('input').check()
                readonly.locator('#gprovider-close').click()
                readonly.locator('summary').filter(has_text='消息明细').click()
                readonly.get_by_label('搜索消息').fill('model')
                self.assertEqual(readonly.locator('#q').evaluate("element=>getComputedStyle(element).fontSize"), '16px')
                with readonly.expect_download() as download_info:
                    readonly.locator('#export-filtered').click()
                raw = Path(download_info.value.path()).read_bytes()
                self.assertTrue(raw.startswith(b'\xef\xbb\xbf'))
                self.assertEqual(len(list(csv.reader(io.StringIO(raw.decode('utf-8-sig'))))), 2)
                readonly.close()
                self.assertFalse(errors, errors)
