import io
import os
import subprocess
import tempfile
import unicodedata
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from opencode_usage import actions, core, dashboard, menu, textboard


class TextboardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.page = self.home/'reports/report.html'
        self.path = self.page.with_suffix('.txt')
        self.ledger = self.home/'ledger.db'

    def payload(self):
        rows = []
        for i, day in enumerate(('2026-10-01', '2026-11-10', '2026-11-11', '2026-11-17', '2026-11-18')):
            created = int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp()*1000)
            rows.append(dict(zip(core.FIELDS, (f'm{i}', f's{i}', created, 'intern', f'model{i}', 100, 20, 5, 50, 0, 0))))
        core.store(rows, self.ledger)
        return dashboard.render(self.ledger, self.page)

    def test_report_generates_text_snapshot_with_same_totals(self):
        payload = self.payload()
        self.assertTrue(self.path.is_file())
        text = self.path.read_text(encoding='utf-8')
        self.assertRegex(text, rf"累计总览\s+│\s+{sum(r['tot'] for r in payload['rows']):,} Token\s+│\s+5 条\s+│")
        self.assertNotIn('数据来源', text)
        self.assertNotIn('去重消息台账', text)
        self.assertNotIn('请勿公开上传', text)
        self.assertNotIn('\x1b', text)
        self.assertTrue(self.page.with_suffix('.md').is_file())

    def test_periods_use_snapshot_date_not_last_record(self):
        payload = self.payload()
        text = textboard.render(payload, now=datetime(2026, 11, 17, 0, tzinfo=timezone.utc))
        plain = text.replace('│', ' ')
        self.assertRegex(plain, r'今日\s+175 Token\s+1 条\s+0\.0000 元')
        self.assertRegex(plain, r'近 7 天\s+350 Token\s+2 条\s+0\.0000 元')
        self.assertRegex(plain, r'近 30 天\s+525 Token\s+3 条\s+0\.0000 元')
        self.assertIn('model2 / intern', text)
        self.assertIn('model3 / intern', text)
        weekly = text.split('── 会话排行')[0]
        self.assertNotIn('model4', weekly)
        self.assertNotIn('model1', weekly)
        self.assertEqual(text.count('50.0 %'), 2)
        weekly = text.split('── 近 7 天模型 · 按 Token 前 5 ──')[1].split('── 会话排行')[0]
        self.assertRegex(weekly, r'参考费用')
        self.assertRegex(weekly, r'50\.0 %\s+│\s+0\.00 元')
        self.assertNotIn('最近活跃', weekly)

    def test_weekly_models_show_top_five_by_tokens(self):
        payload = self.payload()
        latest = payload['rows'][0]
        payload['rows'] = [dict(latest, model=f'm{i}', tot=i) for i in range(1, 7)]
        text = textboard.render(payload, now=datetime(2026, 11, 18, tzinfo=timezone.utc))
        weekly = text.split('── 近 7 天模型 · 按 Token 前 5 ──\n')[1].split('\n\n')[0]
        self.assertEqual([line.split(' / ')[0] for line in weekly.splitlines() if line.startswith('m')],
                         ['m6', 'm5', 'm4', 'm3', 'm2'])
        self.assertIn('28.6 %', weekly)  # 6 / 21, including the sixth model in the denominator.
        self.assertRegex(weekly, r'm6 / intern\s+│\s+6 Token\s+│\s+28\.6 %\s+│\s+0\.00 元')

    def test_model_costs_include_missing_prices_and_non_token_charges(self):
        payload = self.payload()
        payload['rows'][0].update(model='model3', cost=1.234, cost_missing=False)
        payload['rows'][1].update(model='model3', cost=0.5, cost_missing=True)
        text = textboard.render(payload, now=datetime(2026, 11, 18, tzinfo=timezone.utc))
        weekly = next(line for line in text.split('── 会话排行')[0].splitlines() if 'model3 / intern' in line)
        self.assertRegex(weekly, r'│\s+350 Token\s+│\s+100\.0 %\s+│\s+\*1\.73 元$')
        recent = next(line for line in text.split('── 最近活跃模型 · 前 5 ──')[1].splitlines() if 'model3 / intern' in line)
        self.assertRegex(recent, r'│\s+350 Token\s+│\s+\*1\.73 元\s+│\s+2026-11-18 08:00$')

    def test_model_last_activity_is_latest_message_not_last_token_charge(self):
        payload = self.payload()
        payload['rows'][0].update(model='model3', tot=0)
        text = textboard.render(payload, now=datetime(2026, 11, 18, tzinfo=timezone.utc))
        usage, activity = text.split('── 最近活跃会话 · 前 5 ──')
        self.assertNotIn('最近活跃', usage)
        row = next(line for line in activity.splitlines() if 'model3 / intern' in line)
        self.assertIn('175 Token', row)
        self.assertIn('0.00 元', row)
        self.assertTrue(row.endswith(payload['rows'][0]['t']))

    def test_periods_respect_report_timezone(self):
        payload = self.payload()
        payload.update(timezone_offset=-5, timezone='UTC-5')
        text = textboard.render(payload, now=datetime(2026, 11, 17, 2, tzinfo=timezone.utc))
        self.assertIn('2026-11-16 21:00  UTC-5', text)
        self.assertRegex(text.replace('│', ' '), r'今日\s+0 Token\s+0 条\s+0\.0000 元')

    def test_empty_ledger_and_zero_totals(self):
        core.store([], self.ledger)
        payload = dashboard.render(self.ledger, self.page)
        text = textboard.render(payload)
        self.assertIn('暂无用量记录', text)
        self.assertNotIn('用量对比', text)
        self.assertNotIn('按 Token 前 5', text)

    def test_session_ranking_uses_lifetime_tokens_and_keeps_five(self):
        payload = self.payload()
        payload['sessions'] = [dict(id=str(i), title=f'会话 {i}', total=i*100, cost=1.5,
                                    messages=3, missing=1, last=f'2026-11-18 10:0{i}') for i in range(8)]
        text = textboard.render(payload).split('会话排行')[1]
        for rank, i in enumerate(range(7, 2, -1), 1):
            self.assertRegex(text, rf'{rank}\. 会话 {i}\s+│\s+{i*100} Token\s+│\s+3 条\s+│\s+\*1\.5000 元')
        self.assertNotIn('会话 2', text)
        self.assertNotIn('会话 0', text)

    def test_recent_session_cost_includes_history_and_missing_prices(self):
        payload = self.payload()
        rows = payload['rows']
        rows[0].update(sid='s', title='活跃会话', cost=1.234, cost_missing=False)
        rows[1].update(sid='s', title='活跃会话', cost=0.5, cost_missing=True)
        payload['rows'] = rows
        text = textboard.render(payload)
        recent = text.split('── 最近活跃会话 · 前 5 ──')[1].split('── 最近活跃模型')[0]
        self.assertIn('参考费用', recent)
        self.assertRegex(recent, r'1\. 活跃会话\s+│\s+350 Token\s+│\s+\*1\.73 元\s+│\s+2026-11-18 08:00')

    def test_recent_tables_rank_distinct_entries_by_activity_not_usage(self):
        payload = self.payload()
        base = payload['rows'][0]
        payload['rows'] = [dict(base, sid=str(i), title=f'会话 {i}', prov=f'p{i}', model='shared',
                                t=f'2026-11-18 10:0{7-n}', tot=n)
                           for n, i in enumerate((6, 6, 5, 4, 3, 2, 1, 6))]
        payload['rows'][6]['tot'] = 900000
        text = textboard.render(payload)
        sessions, models = text.split('── 最近活跃会话 · 前 5 ──')[1].split('── 最近活跃模型 · 前 5 ──')
        for section, title in ((sessions, '会话 {}'), (models, 'shared / p{}')):
            entries = [line for line in section.splitlines() if line[:1].isdigit()]
            self.assertEqual(len(entries), 5)
            for rank, line in enumerate(entries, 1):
                self.assertTrue(line.startswith(f'{rank}. ' + title.format(7-rank)))
            self.assertRegex(entries[0], r'│\s+8 Token\s+│\s+0\.00 元\s+│\s+2026-11-18 10:07$')

    def test_warnings_and_partial_cost_are_explicit(self):
        payload = self.payload()
        payload['rows'][0]['cost_missing'] = True
        payload['warnings'] = ['存在消息冲突']
        payload['sync'] = {'devices': {'remote': {'stale': True, 'collection_ok': False}}}
        text = textboard.render(payload)
        self.assertNotIn('部分缺价', text)
        self.assertNotIn('（缺价）', text)
        self.assertIn('累计 1 条消息缺价', text)
        self.assertIn('存在消息冲突', text)
        self.assertIn('1 台设备超过 24 小时', text)
        self.assertIn('1 台设备最近一次采集失败', text)

    def test_aggregate_missing_prices_are_not_shown_as_free(self):
        row = dict(zip(core.FIELDS, ('missing', 's', 1000, 'unknown', 'model', 100, 20, 0, 0, 0, 0)))
        core.store([row], self.ledger)
        payload = dashboard.render(self.ledger, self.page)
        text = textboard.render(payload)
        self.assertRegex(text, r'累计总览\s+│\s+120 Token\s+│\s+1 条\s+│\s+缺价')

    def test_narrow_width_and_untrusted_metadata(self):
        payload = self.payload()
        payload['rows'][0]['model'] = '中e\u0301' * 40 + '\x1b[31m\n伪造标题'
        text = textboard.render(payload, now=datetime(2026, 11, 18, tzinfo=timezone.utc), width=30)
        self.assertNotIn('\x1b', text)
        for line in text.splitlines():
            cells = sum(0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in ('W', 'F') else 1 for c in line)
            self.assertLessEqual(cells, 30)

    def test_columns_align_cjk_and_long_values(self):
        self.assertEqual(textboard.token_amount(1234567), '1.23 M Token')
        rows = [textboard.PERIOD, ('今日', '9 Token', '1 条', '缺价'),
                ('累计总览', '1.23 M Token', '200 条', '8.0000 元')]
        lines = list(textboard.table(rows, 78))
        rule = lines.pop(1)
        self.assertEqual(rule, ''.join('┼' if c == '│' else '─' * textboard.cell_width(c) for c in lines[0]))
        for col in zip(*(line.split(textboard.SEP) for line in lines)):
            self.assertEqual(len(set(map(textboard.cell_width, col))), 1)
        for cell, title in zip(lines[0].split(textboard.SEP), textboard.PERIOD):
            self.assertTrue(cell.startswith(title))
        for row, line in zip(rows[1:], lines[1:]):
            cells = line.split(textboard.SEP)
            self.assertTrue(cells[0].startswith(row[0]))
            for cell, value in zip(cells[1:], row[1:]):
                self.assertTrue(cell.endswith(value))
        narrow = list(textboard.table(rows, 28))
        self.assertEqual(len({textboard.cell_width(line) for line in narrow if line.startswith('  ')}), 1)

    def test_wide_snapshot_and_narrow_display_reflow(self):
        payload = self.payload()
        payload['rows'][0]['model'] = '模型' * 40
        text = textboard.render(payload, now=datetime(2026, 11, 18, tzinfo=timezone.utc))
        self.path.write_text(text, encoding='utf-8')
        self.assertTrue(any(textboard.cell_width(line) > 76 for line in self.path.read_text(encoding='utf-8').splitlines()))
        with patch('sys.stdout', io.StringIO()) as output, \
             patch('sys.stdin.isatty', return_value=False), \
             patch('opencode_usage.actions.shutil.get_terminal_size', return_value=os.terminal_size((42, 24))):
            actions.view_textboard(self.home)
        self.assertTrue(all(textboard.cell_width(line) <= 40 for line in output.getvalue().splitlines()))

    def test_long_names_do_not_push_metrics_off_the_line(self):
        payload = self.payload()
        payload['rows'][0]['model'] = '长模型' * 40
        text = textboard.render(payload, now=datetime(2026, 11, 18, tzinfo=timezone.utc))
        lines = list(textboard.display_lines(text, 64))
        self.assertEqual(sum('┼' in line for line in lines), 5)
        weekly_name = next(line for line in lines if line.startswith('长模型'))
        self.assertRegex(weekly_name, r'…\s*│\s+175 Token\s+│\s+50\.0 %\s+│\s+0\.00 元$')
        self.assertLessEqual(textboard.cell_width(weekly_name), 64)
        recent = lines[lines.index('── 最近活跃模型 · 前 5 ──'):]
        recent_name = next(line for line in recent if line.startswith('1. 长模型'))
        self.assertRegex(recent_name, r'…\s*│\s+175 Token\s+│\s+0\.00 元\s+│\s+2026-11-18 08:00$')
        self.assertLessEqual(textboard.cell_width(recent_name), 64)

    def test_partial_cost_is_labelled_without_listing_all_missing_models(self):
        payload = self.payload()
        for row in payload['rows'][:2]:
            row.update(prov='provider', model='same-model', cost_missing=True)
        payload['rows'][2].update(prov='provider', model='other-model', cost_missing=True)
        payload['rows'][-1]['cost'] = 1.5
        text = textboard.render(payload)
        self.assertIn('*1.5000 元', text)
        self.assertIn('3 条消息缺价', text)
        self.assertNotIn('same-model', text.split('── 数据状态 ──')[1])

    def test_wrap_keeps_fields_together_and_indents_continuations(self):
        self.assertEqual(list(textboard.wrap('近期用量  ¥12.3456  中文标题', 16)),
                         ['近期用量', '  ¥12.3456', '  中文标题'])

    def test_missing_snapshot_does_not_generate_or_open_browser(self):
        with patch('sys.stdout', io.StringIO()) as output, \
             patch.object(actions, 'generate_report') as generate, \
             patch.object(actions, 'open_path') as open_path:
            actions.view_textboard(self.home)
        self.assertIn('选 1 刷新', output.getvalue())
        generate.assert_not_called()
        open_path.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_view_without_less_prints_snapshot_and_waits(self):
        self.payload()
        before = self.path.read_bytes()
        with patch('sys.stdout', io.StringIO()) as output, \
             patch.object(output, 'isatty', return_value=True), \
             patch('sys.stdin.isatty', return_value=True), \
             patch('opencode_usage.actions.shutil.which', return_value=None), \
             patch('opencode_usage.terminal.prompt', return_value='') as ask:
            actions.view_textboard(self.home)
        self.assertIn('OCU  /  用量报告', output.getvalue())
        self.assertIn('按回车返回主菜单', output.getvalue())
        ask.assert_called_once()
        self.assertEqual(self.path.read_bytes(), before)

    def test_pager_uses_safe_text_and_returns_to_menu(self):
        self.payload()
        with patch('sys.stdout', io.StringIO()) as output, \
             patch.object(output, 'isatty', return_value=True), \
             patch('sys.stdin.isatty', return_value=True), \
             patch('opencode_usage.actions.shutil.which', return_value='/usr/bin/less'), \
             patch.dict(os.environ, {'TERM': 'xterm'}), \
             patch('opencode_usage.terminal.supports_color', return_value=True), \
             patch('opencode_usage.actions.subprocess.run') as run:
            actions.view_textboard(self.home)
        self.assertEqual(run.call_args.args[0], ['/usr/bin/less', '-X', '-R'])
        self.assertIn('\x1b[1;36m── 用量对比 ──\x1b[0m', run.call_args.kwargs['input'])
        self.assertIn('按 q 返回主菜单', output.getvalue())
        self.assertIn('用量报告', run.call_args.kwargs['input'])
        self.assertEqual(run.call_args.kwargs['env']['LESSSECURE'], '1')

    def test_pager_failure_falls_back_to_text(self):
        self.payload()
        with patch('sys.stdout', io.StringIO()) as output, \
             patch.object(output, 'isatty', return_value=True), \
             patch('sys.stdin.isatty', return_value=True), \
             patch('opencode_usage.actions.shutil.which', return_value='less'), \
             patch.dict(os.environ, {'TERM': 'xterm'}), \
             patch('opencode_usage.actions.subprocess.run', side_effect=subprocess.CalledProcessError(1, 'less')), \
             patch('opencode_usage.terminal.prompt', return_value=''):
            actions.view_textboard(self.home)
        self.assertIn('分页不可用', output.getvalue())
        self.assertIn('OCU  /  用量报告', output.getvalue())

    def test_pipe_prints_without_pager_or_prompt(self):
        self.payload()
        with patch('sys.stdout', io.StringIO()) as output, \
             patch('sys.stdin.isatty', return_value=False), \
             patch('opencode_usage.actions.subprocess.run') as run, \
             patch('opencode_usage.terminal.prompt') as ask:
            actions.view_textboard(self.home)
        self.assertIn('OCU  /  用量报告', output.getvalue())
        run.assert_not_called()
        ask.assert_not_called()

    def test_gbk_output(self):
        self.payload()
        raw = io.BytesIO()
        output = io.TextIOWrapper(raw, encoding='gbk')
        with patch('sys.stdout', output), patch('sys.stdin.isatty', return_value=False):
            actions.view_textboard(self.home)
        output.flush()
        self.assertIn('用量报告', raw.getvalue().decode('gbk'))

    def test_menu_t_does_not_refresh(self):
        core.atomic_json(self.home/'menu-config.json', {'device_name': 'local', 'check_updates': False})
        with patch.object(core, 'DEFAULT_LEDGER', self.ledger), \
             patch('opencode_usage.menu.identity', return_value='local'), \
             patch('opencode_usage.menu.prompt', side_effect=['T', '0']), \
             patch.object(menu, 'refresh') as refresh, \
             patch.object(actions, 'view_textboard') as view, \
             patch('sys.stdout', io.StringIO()) as output:
            menu._main()
        view.assert_called_once_with(self.home)
        refresh.assert_not_called()
        self.assertIn('[t] 文档报告', output.getvalue())
        self.assertIn('文档报告（分页按 q 返回）', output.getvalue())

    def test_csv_export_does_not_replace_text_snapshot(self):
        self.payload()
        self.path.write_text('saved snapshot', encoding='utf-8')
        dashboard.render(self.ledger, self.page, csv_only=True)
        self.assertEqual(self.path.read_text(encoding='utf-8'), 'saved snapshot')


if __name__ == '__main__':
    unittest.main()
