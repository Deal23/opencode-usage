#!/usr/bin/env python3
"""Run an isolated, deterministic synthetic refresh benchmark.

Examples:
    python scripts/performance_baseline.py
    python scripts/performance_baseline.py --quick
    python scripts/performance_baseline.py --rows 1000 5000

The benchmark never reads or writes the user's OCU workspace. It creates a
temporary OpenCode-style source database and ledger, runs the real refresh
workflow, and prints JSON containing stage timings and artifact sizes.
"""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from opencode_usage import automation, core, profiling, safety
from opencode_usage.live_report import LiveReport


DEFAULT_SIZES = (10_000, 100_000)
QUICK_SIZES = (100, 1_000)
BASE_TIMESTAMP_MS = 1767225600000  # 2026-01-01T00:00:00Z


def synthetic_rows(count):
    """Yield stable fictional rows so repeated runs exercise the same shape."""
    if type(count) is not int or count <= 0:
        raise ValueError('row count must be a positive integer')
    for index in range(count):
        yield dict(zip(core.FIELDS, (
            f'message-{index:08d}',
            f'session-{index // 20:06d}',
            BASE_TIMESTAMP_MS + index * 1000,
            'benchmark',
            f'model-{index % 4}',
            1_000 + (index * 17) % 9_000,
            100 + (index * 13) % 700,
            index % 50,
            200 + (index * 7) % 300,
            0,
            0.001 + (index % 17) / 100_000,
        )))


def _write_source(path, rows):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('CREATE TABLE session_message ('
                   'id TEXT, session_id TEXT, time_created INTEGER, type TEXT, data TEXT)')
        values = []
        for row in rows:
            data = {
                'role': 'assistant',
                'model': {'providerID': row['provider'], 'id': row['model']},
                'tokens': {
                    'input': row['input'],
                    'output': row['output'],
                    'reasoning': row['reasoning'],
                    'cache': {'read': row['cache_read'], 'write': row['cache_write']},
                },
                'cost': row['cost'],
                'time': {'created': row['created_ms']},
            }
            values.append((row['message_id'], row['session_id'], row['created_ms'],
                           'assistant', json.dumps(data, separators=(',', ':'))))
        db.executemany('INSERT INTO session_message VALUES (?,?,?,?,?)', values)


def _row_count(path, table):
    with closing(sqlite3.connect(path)) as db:
        return db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]


def _backup_metrics(home):
    """Return validated backup count/bytes and paths without touching user data."""
    try:
        paths = safety.backups(home)
        return len(paths), sum(path.stat().st_size for path in paths), paths
    except Exception:
        return None, None, []


def benchmark_rows(count):
    """Benchmark one row count in a temporary workspace and return JSON-safe data."""
    prepare = profiling.StageTimer()
    with TemporaryDirectory(prefix='ocu-perf-') as folder:
        root = Path(folder)
        home = root / 'workspace'
        home.mkdir()
        fake_home = root / 'home'
        fake_home.mkdir()
        source = root / 'source.db'
        ledger = home / 'ledger.db'
        report = home / 'reports' / 'report.html'

        rows = list(synthetic_rows(count))
        _write_source(source, rows)
        # Start with a populated ledger so backup and report costs are meaningful.
        core.store(rows, ledger)
        config = {'db': str(source), 'device': 'synthetic-device',
                  'device_name': 'Synthetic benchmark'}
        core.atomic_json(home / 'menu-config.json', config)
        prepare.finish()

        with patch.object(core, 'DEFAULT_LEDGER', ledger), \
             patch.object(Path, 'home', return_value=fake_home), \
             patch('sys.stdout', sys.stderr):
            result = automation.refresh(config, 'synthetic-device', home, open_report=False)

        report_status = home / '.state' / 'report-status.json'
        report_rows = 0
        if report_status.exists():
            report_rows = json.loads(report_status.read_text(encoding='utf-8')).get('records', 0)
        backup_count, backup_bytes, backup_paths = _backup_metrics(home)
        verify = profiling.StageTimer()
        backup_verify_ok = None
        if backup_paths:
            try:
                backup_verify_ok = bool(safety.verify_backup(backup_paths[0]).get('ok'))
            except Exception:
                backup_verify_ok = False
        verify.finish()
        live = LiveReport(report)
        bootstrap = profiling.StageTimer()
        live_bytes = len(live.read()) if report.exists() else 0
        bootstrap.finish()
        return {
            'rows': count,
            'source_rows': _row_count(source, 'session_message'),
            'ledger_rows': _row_count(ledger, 'usage'),
            'report_rows': report_rows,
            'ledger_bytes': ledger.stat().st_size,
            'report_html_bytes': report.stat().st_size if report.exists() else 0,
            'interactive_html_bytes': live_bytes,
            'interactive_prepare_ms': bootstrap.as_dict()['total'],
            'backup_count': backup_count,
            'backup_bytes': backup_bytes,
            'backup_verify_ms': verify.as_dict()['total'],
            'backup_verify_ok': backup_verify_ok,
            'prepare_ms': prepare.as_dict()['total'],
            'ok': result['ok'],
            'errors': result.get('errors', []),
            'timings_ms': result['timings_ms'],
        }


def run_benchmark(sizes):
    sizes = tuple(sizes)
    if not sizes or any(type(size) is not int or size <= 0 for size in sizes):
        raise ValueError('sizes must contain positive integers')
    if sizes == QUICK_SIZES:
        mode = 'quick'
    elif sizes == DEFAULT_SIZES:
        mode = 'standard'
    else:
        mode = 'custom'
    return {
        'mode': mode,
        'sizes': list(sizes),
        'results': [benchmark_rows(size) for size in sizes],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--quick', action='store_true',
                       help=f'run smoke sizes {QUICK_SIZES[0]:,}/{QUICK_SIZES[1]:,}')
    group.add_argument('--rows', action='append', nargs='+', type=int, metavar='ROW',
                       help='run custom positive row counts; may be repeated')
    args = parser.parse_args(argv)
    sizes = (QUICK_SIZES if args.quick else
             tuple(size for pair in args.rows for size in pair) if args.rows else DEFAULT_SIZES)
    if any(size <= 0 for size in sizes):
        parser.error('row counts must be positive')
    try:
        payload = run_benchmark(sizes)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
