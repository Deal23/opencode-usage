"""Optional real-browser integration tests using isolated sample data."""
import csv
import io
import os
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

from opencode_usage import core, dashboard, menu, report_server
import test_sync


@unittest.skipUnless(sync_playwright, 'Playwright is optional')
class BrowserIntegrationTests(unittest.TestCase):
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
        with patch.object(core, 'DEFAULT_LEDGER', ledger), patch('opencode_usage.menu.identity', return_value='local'), patch('opencode_usage.menu.ensure_linux_path'), patch('opencode_usage.menu.prompt', side_effect=['v', '0']), patch('opencode_usage.actions.view_report') as view, patch('opencode_usage.sessions.list_sessions', side_effect=lambda: list(fake_sessions)), patch('opencode_usage.sessions.active_ids', return_value=set()), patch('opencode_usage.sessions.api', side_effect=fake_api):
            menu._main()
            callbacks = view.call_args.kwargs
            url = report_server.start(page_path, **callbacks)
            with sync_playwright() as playwright:
                edge = Path('/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge')
                browser_path = os.environ.get('OCU_BROWSER_PATH') or (str(edge) if edge.is_file() else None)
                launch = {'headless': True}
                if browser_path:
                    launch['executable_path'] = browser_path
                browser = playwright.chromium.launch(**launch)
                page = browser.new_page(viewport={'width': 1440, 'height': 900})
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.goto(url)
                page.locator('#manage-status').get_by_text('点击会话改名', exact=False).wait_for()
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
                page.locator('#manage-status').get_by_text('点击会话改名', exact=False).wait_for()
                self.assertEqual(page.evaluate('DATA.rows.length'), 1)
                self.assertTrue(page.locator('#gprovider-options label').filter(has_text='p').locator('input').is_checked())
                page.locator('#greset').click()
                page.set_viewport_size({'width': 390, 'height': 900})
                page.locator('#gmodel').click()
                dialog_box = page.locator('#gmodel-dialog').bounding_box()
                self.assertGreaterEqual(dialog_box['x'], 0)
                self.assertLessEqual(dialog_box['x'] + dialog_box['width'], 390)
                self.assertEqual(page.locator('#gmodel-options label').first.evaluate("element=>getComputedStyle(element).whiteSpace"), 'normal')
                page.locator('#gmodel-close').click()
                page.set_viewport_size({'width': 1440, 'height': 900})
                page.locator('#settings-open').click()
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
                self.assertFalse(page.locator('#export-compress').is_checked())
                page.locator('#export-dir').fill(str(export_dir))
                page.locator('#export-compress').check()
                page.locator('#export-dir-save').click()
                page.locator('.group-status').get_by_text('本地快照导出设置已保存', exact=False).wait_for()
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
                page.locator('#settings-save').click()
                page.locator('.group-status').get_by_text('已更新', exact=False).wait_for()
                self.assertEqual(callbacks['settings']('settings-get', {})['timezone_offset'], 9)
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
                page.locator('#settings-close').click()
                page.locator('#settings-open').click()
                page.wait_for_function("!document.querySelector('#settings-save').disabled")
                self.assertTrue(page.locator('#sync-compress').is_checked())
                self.assertTrue(page.locator('#export-compress').is_checked())
                with patch('opencode_usage.report_server.choose_snapshot', return_value=str(snapshot)) as picker:
                    page.locator('#import-snapshot').click()
                    page.locator('#confirm-dialog').wait_for(state='visible')
                    page.locator('#confirm-accept').click()
                    page.locator('.group-status').get_by_text('导入完成', exact=False).wait_for()
                    picker.assert_called_once()
                    self.assertTrue(snapshot.exists())
                with patch('opencode_usage.menu.update.install', return_value=True) as install:
                    page.locator('#install-update').click()
                    page.locator('#confirm-dialog').wait_for(state='visible')
                    page.locator('#confirm-input').fill('2')
                    page.locator('#confirm-accept').click()
                    page.locator('.group-status').get_by_text('重新运行', exact=False).wait_for()
                    install.assert_called_once()
                    self.assertFalse(callbacks['active']())
                readonly = browser.new_page(viewport={'width': 390, 'height': 900})
                readonly.on('pageerror', lambda error: errors.append(str(error)))
                readonly.goto(page_path.resolve().as_uri())
                readonly.locator('#readonly-banner').wait_for(state='visible')
                self.assertTrue(readonly.locator('#refresh-report').is_disabled())
                self.assertTrue(readonly.locator('#settings-open').is_disabled())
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
                browser.close()
