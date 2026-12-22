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
def _chromium_browser(*, home=None):
    edge = Path('/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge')
    browser_path = os.environ.get('OCU_BROWSER_PATH') or (str(edge) if edge.is_file() else None)
    # Isolate the browser process without hiding Playwright's installed executable from its driver.
    env = dict(os.environ, HOME=str(home)) if home is not None else None
    with sync_playwright() as playwright:
        with playwright.chromium.launch(headless=True, executable_path=browser_path, env=env) as browser:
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
    with TemporaryDirectory() as folder, _chromium_browser(home=folder) as browser, browser.new_context(offline=True) as context:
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
        with TemporaryDirectory() as folder, _chromium_browser(home=folder) as browser, \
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

    def test_offline_copy_usage_summary(self):
        with TemporaryDirectory() as folder, _chromium_browser(home=folder) as browser, \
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
                reads = []  # Both requests use the same nonblocking workspace lock.
                page.on('response', lambda r: reads.append('settings ready') if r.url.endswith('/settings-get') else None)
                page.on('request', lambda r: reads.append('load prices') if r.url.endswith('/prices-get') else None)
                with page.expect_response(lambda r: r.url.endswith('/prices-get')) as loaded:
                    prices.press('Enter')
                self.assertTrue(loaded.value.ok)
                self.assertEqual(reads, ['settings ready', 'load prices'])
                expect(page.locator('#settings-dialog #price-missing')).to_be_visible()  # Existing price group is open.
                page.wait_for_function("!document.querySelector('#settings-save').disabled")
                page.locator('#settings-dialog summary').get_by_text('同步设置').click()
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
                page.locator('#backup-compress').check()
                page.locator('#settings-save').click()
                page.locator('.group-status').get_by_text('已更新', exact=False).wait_for()
                settings = callbacks['settings']('settings-get', {})
                self.assertEqual(settings['timezone_offset'], 9)
                self.assertIs(settings['compress_backups'], False)
                page.locator('#backup-settings-save').click()
                page.locator('.group-status').get_by_text('台账备份设置已保存', exact=False).wait_for()
                self.assertIs(callbacks['settings']('settings-get', {})['compress_backups'], True)
                page.locator('[data-action="backup-create"]').click()
                page.locator('.group-status').get_by_text('备份已保存', exact=False).wait_for()
                page.get_by_text('换机请另存 ledger.db', exact=False).wait_for()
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
