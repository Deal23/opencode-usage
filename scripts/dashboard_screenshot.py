#!/usr/bin/env python3
"""Regenerate the README dashboard image using fictional, isolated data."""
import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import patch

from opencode_usage import core, dashboard


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--browser', help='指定 Chromium 兼容浏览器路径；默认使用 Playwright 的无头 Chromium')
    args = parser.parse_args()
    output = Path(__file__).resolve().parents[1] / 'docs/images/dashboard.png'
    with TemporaryDirectory() as tmp:
        home = Path(tmp)
        start = datetime(2026, 10, 1, tzinfo=timezone.utc)
        rows = []
        for day in range(30):
            for index in range(5 + day % 6):
                timestamp = start + timedelta(days=day, hours=2 + index * 2)
                rows.append(dict(zip(core.FIELDS, (
                    f'message-{day}-{index}', f'session-{day // 3}', int(timestamp.timestamp() * 1000),
                    'example', ('model-alpha', 'model-beta')[index % 2],
                    125000 + day * 4100, 15000 + index * 1200, 0, 80000 + index * 6000, 0, 0.12,
                ))))
        ledger, page = home / 'ledger.db', home / 'report.html'
        core.store(rows, ledger)
        sessions = [
            {'会话ID': 'ses-example-1', '会话标题': '示例项目分析', '目录': '/projects/example',
             '设备': '示例设备', '模型': 'example/model-alpha', '状态': '未归档',
             '总token': 1250000, '已记录花费CNY': 8.64,
             '最近更新北京时间': '2026-10-31 18:30'},
            {'会话ID': 'ses-example-2', '会话标题': '数据处理与可视化', '目录': '/projects/demo',
             '设备': '示例设备', '模型': 'example/model-beta', '状态': '未归档',
             '总token': 845000, '已记录花费CNY': 5.32,
             '最近更新北京时间': '2026-10-30 14:20'},
        ]
        with patch.object(Path, 'home', return_value=home):
            dashboard.render(ledger, page, device_name='示例设备', local_sessions=sessions)
        if args.browser:
            subprocess.run([args.browser, '--headless', '--disable-gpu', '--hide-scrollbars',
                            '--use-mock-keychain', '--password-store=basic', '--no-first-run',
                            '--force-device-scale-factor=1', '--window-size=1440,1280',
                            f'--user-data-dir={home / "browser"}', f'--screenshot={output}', page.as_uri()], check=True)
        else:
            try:
                from playwright.sync_api import sync_playwright
            except ImportError:
                parser.error('请先安装 Playwright 和 Chromium，或通过 --browser 指定浏览器。')
            with sync_playwright() as playwright, playwright.chromium.launch(headless=True) as browser:
                tab = browser.new_page(viewport={'width': 1440, 'height': 1280}, offline=True)
                tab.goto(page.as_uri())
                tab.wait_for_function('preferencesReady && DATA.rows.length === 225')
                tab.screenshot(path=output)
    print(f'已生成 {output}')


if __name__ == '__main__':
    main()
