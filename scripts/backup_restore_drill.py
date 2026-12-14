#!/usr/bin/env python3
"""Exercise backup verification and restore using only synthetic temporary data."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory


def main(argv=None):
    # Keep JSON and diagnostics readable under Windows non-UTF-8 code pages.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--json', action='store_true', help='输出 JSON，适合脚本')
    parser.add_argument('--gzip', action='store_true', help='在临时工作目录中演练 gzip 台账备份')
    args = parser.parse_args(argv)
    try:
        # Prefer the checkout beside this script when run without installation.
        source = Path(__file__).resolve().parents[1]/'src'
        if source.is_dir() and str(source) not in sys.path:
            sys.path.insert(0, str(source))
        with TemporaryDirectory(prefix='ocusage-backup-drill-') as temporary:
            root = Path(temporary)
            isolated_home = root/'home'
            isolated_home.mkdir()
            saved_environment = {name: os.environ.get(name) for name in ('HOME', 'USERPROFILE')}
            os.environ['HOME'] = str(isolated_home)
            os.environ['USERPROFILE'] = str(isolated_home)
            try:
                from opencode_usage import core, safety

                workspace = root/'workspace'
                workspace.mkdir()
                ledger = workspace/'ledger.db'
                rows = [
                    dict(zip(core.FIELDS, (
                        'drill-message-1', 'drill-session-1', 1000,
                        'drill', 'drill-model', 10, 2, 0, 0, 0, 0.01))),
                    dict(zip(core.FIELDS, (
                        'drill-message-2', 'drill-session-1', 2000,
                        'drill', 'drill-model', 20, 3, 0, 0, 0, 0.02))),
                ]
                core.store(rows, ledger, sources={
                    row['message_id']: [{'id': 'drill-device', 'name': 'Drill Device'}]
                    for row in rows})
                core.atomic_json(workspace/'menu-config.json', {
                    'device_name': 'Restore Drill Fixture', 'backup_keep': 2, 'compress_backups': args.gzip})
                selected = safety.backup(workspace, 'drill')
                if args.gzip and not selected.name.endswith('.db.gz'):
                    raise ValueError('未生成所请求的 gzip 台账备份')
                with closing(core.connect(ledger)) as connection, connection:
                    connection.execute("UPDATE usage SET input=999999 WHERE message_id='drill-message-1'")

                result = safety.drill(workspace, selected)
                with closing(core.readonly(ledger)) as connection:
                    unchanged = connection.execute(
                        "SELECT input FROM usage WHERE message_id='drill-message-1'").fetchone()[0] == 999999
                if not unchanged:
                    raise ValueError('恢复演练修改了源工作目录')
                result['source_workspace_unchanged'] = True
            finally:
                for name, value in saved_environment.items():
                    if value is None:
                        os.environ.pop(name, None)
                    else:
                        os.environ[name] = value
    except Exception as exc:
        result = dict(ok=False, error=str(exc))

    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    elif result['ok']:
        counts = ', '.join(f'{table}={count}' for table, count in result['counts'].items())
        print(f'恢复演练成功：{result["backup"]} · {counts} · 源工作目录未修改')
    else:
        print(f'恢复演练失败：{result["error"]}', file=sys.stderr)
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
