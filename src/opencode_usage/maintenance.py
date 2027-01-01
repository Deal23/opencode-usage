"""Refresh scheduling and conservative reuse of unchanged local artifacts."""
from datetime import datetime
import json
from pathlib import Path
import threading
import time

from . import core, files, safety, workspace, __version__


class Scheduler:
    def __init__(self):
        self.stop = threading.Event()
        self.thread = None

    def start(self, home, config, refresh):
        def loop():
            previous = time.monotonic()
            while not self.stop.wait(5):
                minutes = config.get('refresh_minutes', 0)
                if type(minutes) is not int or not 1 <= minutes <= 1440:
                    previous = time.monotonic()
                    continue
                if time.monotonic() - previous < minutes*60:
                    continue
                updated = False
                try:
                    result = refresh()
                    ok, errors = result['ok'], result.get('errors', [])
                    updated = result.get('report_updated', False) and not result.get('report_reused')
                except Exception as exc:
                    ok, errors = False, [str(exc)]
                previous = time.monotonic()
                try:
                    core.atomic_json(workspace.state_path(home, 'scheduled.json'),
                                     dict(at=datetime.now().astimezone().isoformat(timespec='seconds'),
                                          ok=ok, errors=errors, updated=updated))
                except (OSError, ValueError):
                    pass
        self.thread = threading.Thread(target=loop, daemon=True, name='ocu-refresh')
        self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join()


def db_stamp(path):
    return [files.file_stamp(Path(str(path)+suffix)) for suffix in ('','-wal','-journal')]


def load(path):
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def refresh_backup(home):
    ledger = home/'ledger.db'
    if not ledger.exists():
        return
    path = workspace.state_path(home, 'refresh-backup.json')
    stamp = core.content_hash(dict(db=db_stamp(ledger), compress=load(home/'menu-config.json').get('compress_backups')))
    old = load(path)
    if stamp == old.get('stamp'):
        entries = safety.backups(home)
        if entries and entries[0].name == old.get('name') and safety.reuse_verified_backup(entries[0]):
            return
    saved = safety.backup(home, 'refresh')
    if isinstance(saved, Path):
        core.atomic_json(path, dict(stamp=stamp, name=saved.name))


def report_key(home, sessions, config):
    from .reporting import report_settings
    from .reference_costs import legacy_snapshot
    settings = report_settings(home)
    today = datetime.now(settings.pop('tz')).date().isoformat()
    return core.content_hash(dict(db=db_stamp(home/'ledger.db'), settings=settings,
        prices=legacy_snapshot(home), sessions=sessions, name=config.get('device_name'),
        sync=files.file_stamp(workspace.state_path(home,'sync-state.json')),
        live=files.file_stamp(Path.home()/'.config/opencode/opencode.json'),
        version=__version__, day=today,
        assets=[files.file_stamp(p) for p in sorted(Path(__file__).parent.glob('dashboard*'))]))


def refresh_report(home, device, sessions, config, open_report):
    from . import actions
    page = home/'reports/report.html'
    cache = workspace.state_path(home, 'render-cache.json')
    def outputs():
        return [files.file_stamp(page.with_suffix(ext)) for ext in ('.html','.md','.txt')]
    try:
        key = report_key(home, sessions, config)
        old = load(cache)
        stamps = outputs()
        if (open_report is False and all(stamps) and key == old.get('key')
                and old.get('outputs') == [list(v) for v in stamps] and not (home/'reports/total.snapshot.json').exists()):
            return True, True
    except (OSError, ValueError, TypeError):
        key = None
    ok = actions.show_report(device, sessions, open_report=open_report) is not None
    if ok and key:
        try:
            core.atomic_json(cache, dict(key=key, outputs=outputs()))
        except OSError:
            pass
    return ok, False
