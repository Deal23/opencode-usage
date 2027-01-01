import hashlib
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from opencode_usage import markdown, textboard


class CountingRows(list):
    def __init__(self, values=()):
        super().__init__(values)
        self.iterations = 0

    def __iter__(self):
        self.iterations += 1
        return super().__iter__()


def report_payload():
    rows = []
    values = [
        ('2026-11-19 11:00', '2026-11-19', 'm7', 's0', '未来', 'p0', 'model0', 40, .4, True),
        ('2026-11-18 10:00', '2026-11-18', 'm6', 's1', '会话一', 'p1', 'model1', 30, .3, False),
        ('2026-11-18 09:00', '2026-11-18', 'm5', 's2', '会话二', 'p2', 'model2', 20, .2, True),
        ('2026-11-17 10:00', '2026-11-17', 'm4', 's3', '会话三', 'p3', 'model3', 10, .1, False),
        ('2026-11-17 09:00', '2026-11-17', 'm3', 's4', '会话四', 'p4', 'model4', 7, 0, True),
        ('2026-11-01 10:00', '2026-11-01', 'm2', 's5', '会话五', 'p5', 'model5', 6, 0, False),
        ('2026-10-01 10:00', '2026-10-01', 'm1', 's6', '会话六', 'p6', 'model6', 5, 0, False),
        ('2026-11-18 08:00', '2026-11-18', 'm0', 's1', '会话一', 'p1', 'model1', 1, .01, False),
    ]
    for t, day, mid, sid, title, prov, model, total, cost, missing in values:
        rows.append(dict(t=t, d=day, h=int(t[11:13]), message_id=mid, sid=sid, title=title,
                         proj='项目', prov=prov, model=model, tot=total, cost=cost,
                         cost_missing=missing, reason=total//2, cr=total, cw=total*2,
                         **{'in': total*3, 'out': total}))
    daily = [
        dict(date='2026-10-01', total=5, cost=0, missing=0),
        dict(date='2026-10-15', total=0, cost=0, missing=1),
        dict(date='2026-11-01', total=6, cost=0, missing=0),
        dict(date='2026-11-17', total=17, cost=.1, missing=1),
        dict(date='2026-11-18', total=51, cost=.51, missing=1),
    ]
    models = [dict(prov=f'p{i}', model=f'model{i}', total=total, messages=1,
                   cost=cost, missing=missing)
              for i, total, cost, missing in
              ((1, 31, .31, 0), (0, 40, .4, 1), (2, 20, .2, 1), (3, 10, .1, 0),
               (4, 7, 0, 1), (5, 6, 0, 0), (6, 5, 0, 0))]
    sessions = [dict(id=f's{i}', title=f'会话 {i}', total=total, messages=1,
                     cost=cost, missing=missing, last='2026-11-18 10:00', devices='设备甲')
                for i, total, cost, missing in
                ((0, 40, .4, 1), (1, 31, .31, 0), (2, 20, .2, 1), (3, 10, .1, 0),
                 (4, 7, 0, 1), (5, 6, 0, 0), (6, 5, 0, 0))]
    return dict(rows=rows, models=models, sessions=sessions, activity_daily=daily,
                daily=daily, days=[d['date'] for d in daily], activity_hours=[
                    dict(date='2026-11-18', weekday=2, hour=10, total=51),
                    dict(date='2026-11-17', weekday=1, hour=10, total=17)],
                devices=[dict(name='设备甲', messages=8, total=119, cost=1.01, missing=3)],
                current_sessions=[dict(会话标题='本机|会话', 模型='p / m', 总token=7,
                                       状态='未归档', 最近更新北京时间='2026-11-18 10:00')],
                projects=[dict(name='项目', devices='设备甲', total=119)],
                timezone='UTC+8', timezone_offset=8, local_device='本机',
                warnings=['消息冲突'], sync={'devices': {'a': {'stale': True, 'collection_ok': False}}})


def empty_payload():
    payload = report_payload()
    for key in ('rows', 'models', 'sessions', 'activity_daily', 'daily', 'days',
                'activity_hours', 'devices', 'current_sessions', 'projects'):
        payload[key] = []
    payload['warnings'] = []
    payload['sync'] = {}
    return payload


class MarkdownTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dest = Path(self.temp.name) / 'report.md'

    def write_report(self, payload):
        fixed = datetime(2026, 1, 2, 3, 4, tzinfo=timezone.utc)
        with patch.object(markdown, 'datetime', wraps=datetime) as clock:
            clock.now.return_value = fixed
            markdown.write(payload, self.dest)
        return self.dest.read_bytes()

    def assert_golden(self, raw, digest):
        normalized = raw.replace(b'\r\n', b'\n')
        self.assertEqual(hashlib.sha256(normalized).hexdigest(), digest)
        if b'\r\n' in raw:
            self.assertNotIn(b'\n', raw.replace(b'\r\n', b''))
        else:
            self.assertNotIn(b'\r\n', raw)

    def test_output_is_byte_identical_and_rows_are_read_once(self):
        payload = report_payload()
        payload['rows'] = CountingRows(payload['rows'])
        raw = self.write_report(payload)
        # Golden bytes captured from the pre-refactor implementation.
        self.assert_golden(raw, '7eb7772a8b9764bc3c9d649fc3cdbafd2a0a0237217b3df1ebb440764c85f394')
        self.assertEqual(payload['rows'].iterations, 1)
        text = raw.decode('utf-8').replace('\r\n', '\n')
        self.assertIn('| 近 30 天 | 2026-10-20 | 2026-11-18 | 114 |', text)
        self.assertIn('| 近一周 | 2026-11-12 | 2026-11-18 | 108 |', text)
        self.assertIn('## 本机现存会话 · 本机', text)
        self.assertIn('本机\\|会话', text)
        self.assertNotIn('## 文件与统计口径', text)
        self.assertNotIn('仅列有记录的日期', text)
        self.assertTrue(text.endswith('\n参考费用缺价 3 条；费用汇总仅包含已知部分，不应将未知视为免费。\n'))

    def test_empty_report_is_byte_identical(self):
        raw = self.write_report(empty_payload())
        self.assert_golden(raw, '60d298723b556d7a77f4115ef96bacbaff1e3eec7cdcad0d7eec22f2ece04d7e')
        text = raw.decode('utf-8').replace('\r\n', '\n')
        self.assertIn('统计范围：无数据 至 无数据。', text)
        self.assertIn('| 全部 | — | — | 0 | ¥0.0000 |', text)
        self.assertNotIn('参考费用缺价', text)


class TextboardTests(unittest.TestCase):
    now = datetime(2026, 11, 18, 12, tzinfo=timezone.utc)

    def test_output_is_identical_and_rows_are_read_once(self):
        payload = report_payload()
        payload['rows'] = CountingRows(payload['rows'])
        text = textboard.render(payload, now=self.now)
        # Golden bytes captured from the pre-refactor implementation.
        self.assertEqual(hashlib.sha256(text.encode('utf-8')).hexdigest(),
                         '0580d4f050305ecdc85d65874bc95c31db2cf59364e698fdd59edb745c3b0073')
        self.assertEqual(payload['rows'].iterations, 1)
        plain = text.replace('│', ' ')
        self.assertRegex(plain, r'今日\s+51 Token\s+3 条\s+\*0\.5100 元')
        self.assertRegex(plain, r'近 7 天\s+68 Token\s+5 条\s+\*0\.6100 元')
        self.assertRegex(plain, r'近 30 天\s+74 Token\s+6 条\s+\*0\.6100 元')
        self.assertRegex(plain, r'累计总览\s+119 Token\s+8 条\s+\*1\.0100 元')
        recent = text.split('── 最近活跃会话 · 前 5 ──')[1].split('── 最近活跃模型')[0]
        self.assertIn('1. 未来', recent)
        self.assertRegex(recent, r'2\. 会话一\s+│\s+31 Token\s+│\s+0\.31 元')
        self.assertNotIn('会话五', recent)
        self.assertNotIn('会话六', recent)

    def test_empty_report_is_identical(self):
        text = textboard.render(empty_payload(), now=self.now)
        self.assertEqual(hashlib.sha256(text.encode('utf-8')).hexdigest(),
                         '2ab27f6c96bb679fb13af2d9106bea4b396593653bdf0e6bed412644004f3a4d')
        self.assertIn('暂无用量记录', text)
        self.assertNotIn('用量对比', text)

    def test_zero_token_row_keeps_recent_activity_without_weekly_model(self):
        payload = empty_payload()
        payload['rows'] = [dict(report_payload()['rows'][1], tot=0, cost=0, cost_missing=False)]
        text = textboard.render(payload, now=self.now)
        self.assertNotIn('── 近 7 天模型', text)
        self.assertIn('── 最近活跃会话 · 前 5 ──', text)
        self.assertRegex(text.replace('│', ' '), r'今日\s+0 Token\s+1 条\s+0\.0000 元')

    def test_weekly_model_ties_keep_stable_model_provider_order(self):
        payload = empty_payload()
        payload['rows'] = [dict(report_payload()['rows'][1], sid=f's{i}', model=f'm{i}',
                                prov=f'p{i}', tot=10) for i in range(7)]
        text = textboard.render(payload, now=self.now)
        weekly = text.split('── 近 7 天模型 · 按 Token 前 5 ──')[1].split('── 会话排行')[0]
        names = [line.split(' / ')[0] for line in weekly.splitlines()
                 if line.startswith('m') and ' / ' in line]
        self.assertEqual(names, ['m0', 'm1', 'm2', 'm3', 'm4'])


if __name__ == '__main__':
    unittest.main()
