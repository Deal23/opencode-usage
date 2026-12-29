"""Local identity, path discovery, and change summaries."""
import json
import os
from pathlib import Path
import sqlite3
from contextlib import closing
import uuid

from . import core
from .paths import local_path


DEFAULT_COMPRESS_EXPORTS = True


def compression_enabled(config, key):
    """Only local exports default to gzip; exchange snapshots and backups stay opt-in."""
    enabled = config.get(key, DEFAULT_COMPRESS_EXPORTS if key == 'compress_exports' else False)
    if type(enabled) is not bool:
        raise ValueError(f'压缩设置 {key} 必须为 true 或 false')
    return enabled


def custom_export_retention(config):
    enabled = config.get('keep_latest_custom_export', False)
    if type(enabled) is not bool:
        raise ValueError('自定义目录设置 keep_latest_custom_export 必须为 true 或 false')
    return enabled


def save_backup_compression(home, config, enabled):
    """Commit the new-backup preference without changing existing artifacts."""
    candidate = dict(config, compress_backups=enabled)
    compression_enabled(candidate, 'compress_backups')
    core.atomic_json(home/'menu-config.json', candidate)
    config['compress_backups'] = enabled


def configuration(home):
    """Read and normalize the shared menu/automation configuration."""
    path = home/'menu-config.json'
    data = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    if not isinstance(data, dict):
        raise ValueError('菜单配置必须是 JSON 对象')
    for key in ('compress_exports', 'compress_snapshots', 'compress_backups'):
        compression_enabled(data, key)
    custom_export_retention(data)
    if type(data.get('sync_locks',False)) is not bool:
        raise ValueError('计价锁同步设置 sync_locks 必须为 true 或 false')
    minutes = data.get('refresh_minutes',0)
    if type(minutes) is not int or not 0 <= minutes <= 1440:
        raise ValueError('刷新间隔必须是 0–1440 的整数分钟')
    for key in ('db', 'exchange'):
        if data.get(key):
            data[key] = str(local_path(data[key]))
    return data


def save_configuration(home, config):
    """Refresh progress must not rewrite unchanged user preferences."""
    path = home/'menu-config.json'
    try:
        saved = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(saved, dict):
            raise ValueError('菜单配置必须是 JSON 对象')
        if saved == config:
            return
    except FileNotFoundError:
        pass
    core.atomic_json(path, config)


def _identity_value(path):
    """Read a non-empty identity without letting corrupt state escape as KeyError/TypeError."""
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise ValueError(f'设备身份文件无效：{path}') from exc
    value = data.get('id') if isinstance(data, dict) else None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'设备身份文件无效：{path}')
    return value


def identity(config, home, confirm):
    path = Path.home() / '.config/ocusage/identity.json'
    configured = config.get('device')
    if configured is not None and (not isinstance(configured, str) or not configured.strip()):
        raise ValueError('工作目录设备身份无效，已阻止写入')
    if path.exists():
        local = _identity_value(path)
    else:
        if configured and not confirm('首次绑定：确认此工作目录属于当前机器？[y/N]：'):
            raise ValueError('未绑定。请使用独立工作目录，不要接管其他设备台账。')
        local = configured or str(uuid.uuid4())
        core.atomic_json(path, {'id': local})
    owner = home / 'workspace-owner.json'
    owned = owner.exists()
    if owned and _identity_value(owner) != local:
        raise ValueError('此工作目录属于其他设备，已阻止写入。请在 ~/.config/ocusage/workspace.json 指向本机独立目录；其他设备数据通过快照导入。')
    if configured and configured != local:
        raise ValueError('工作目录设备身份与本机不符，已阻止写入。请使用本机独立工作目录。')
    if not owned:
        core.atomic_json(owner, {'id': local})
    return local


def local_source_enabled(config):
    """An explicit path takes precedence; old workspaces keep automatic discovery."""
    auto = config.get('auto_discover_db', True)
    if type(auto) is not bool:
        raise ValueError('自动发现数据源设置 auto_discover_db 必须为 true 或 false')
    return bool(config.get('db')) or auto


def discover(config):
    if not local_source_enabled(config):
        return None
    if config.get('db'):
        path = local_path(config['db'])
        if not path.is_file():
            raise ValueError(f'指定的数据库不存在：{path}；请在设置中修改数据库路径，不会自动切换到其他库。')
        return path
    candidates = []
    candidates += [Path(os.environ.get('XDG_DATA_HOME', Path.home()/'.local/share'))/'opencode/opencode.db', core.DEFAULT_DB]
    for key in ('LOCALAPPDATA', 'APPDATA'):
        if os.environ.get(key):
            candidates.append(Path(os.environ[key])/'opencode/opencode.db')
    for path in candidates:
        if path.is_file():
            try:
                with closing(core.readonly(path)) as c:
                    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if tables & {'message', 'session_message'}:
                    return path
            except sqlite3.Error:
                pass
    return None


def validate_device_name(name):
    """Validate and normalize a user-visible device name in one place."""
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 80 or any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise ValueError('设备名应不超过 80 字，且不含控制字符')
    return name.strip()


def validate_source(path, schema=True):
    """Validate an explicitly selected source; terminal setup may defer schema checks."""
    db = local_path(path)
    if not db.is_file():
        raise ValueError('文件不存在，配置未修改')
    if schema:
        with core.source_connection(db) as source:
            core.source_rows(source)
    return db.resolve()


def configured_providers():
    """Read optional OpenCode provider configuration without trusting its shape."""
    try:
        data = json.loads((Path.home()/'.config/opencode/opencode.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    providers = data.get('providers', {}) if isinstance(data, dict) else {}
    return providers if isinstance(providers, dict) else {}


def update_device_name(ledger, config, device, name):
    """Update provenance and in-memory config together; callers persist the config."""
    name = validate_device_name(name)
    with closing(core.connect(ledger)) as c, c:
        c.execute('UPDATE message_sources SET device_name=? WHERE device_id=?', (name, device))
    config['device_name'] = name
    config.setdefault('device_aliases', {})[device] = name
    return name


def state(ledger):
    if not ledger.exists():
        return {}
    with closing(core.readonly(ledger)) as c:
        return {r[0]: r[1:] for r in c.execute('SELECT '+','.join(core.FIELDS)+' FROM usage')}


def changes(before, after):
    return len(after.keys()-before.keys()), sum(before[k] != after[k] for k in before.keys() & after.keys())


class LedgerDiff:
    """Reusable SQL snapshot/diff for refresh stages without full Python row loads.

    Normal ledgers keep one read-only connection and a temporary SQLite snapshot.
    WSL snapshot connections cannot observe later writes, so they deliberately use
    the compatible state() fallback rather than returning stale counts.
    """

    def __init__(self, ledger):
        self.ledger = Path(ledger)
        self._db = None
        self._before = None
        self._ready = False
        self._use_state = False
        if self.ledger.is_file():
            try:
                self._open()
                self._snapshot()
            except Exception:
                self.close()
                raise

    def _open(self):
        from .wsl_sqlite import SnapshotConnection
        self._db = core.readonly(self.ledger)
        if isinstance(self._db, SnapshotConnection):
            self._db.close()
            self._db = None
            self._use_state = True

    def _snapshot(self):
        if self._use_state:
            self._before = state(self.ledger)
            self._ready = True
            return
        if self._db is None:
            if not self.ledger.is_file():
                self._ready = False
                return
            self._open()
            if self._use_state:
                self._before = state(self.ledger)
                self._ready = True
                return
        self._db.execute('DROP TABLE IF EXISTS temp.ocu_usage_before')
        self._db.execute('CREATE TEMP TABLE ocu_usage_before AS SELECT ' + ','.join(core.FIELDS) + ' FROM main.usage')
        self._db.commit()
        self._ready = True

    def checkpoint(self):
        """Start a new diff after the previous stage's counts were consumed."""
        if not self.ledger.is_file():
            self.close()
            self._ready = False
            self._before = None
            return
        self._snapshot()

    def changes(self):
        if not self.ledger.is_file():
            return 0, 0
        if not self._ready:
            return self.count(), 0
        if self._use_state:
            return changes(self._before, state(self.ledger))
        fields = core.FIELDS[1:]
        comparison = ' OR '.join(f'a.{field} <> b.{field}' for field in fields)
        added = self._db.execute(
            'SELECT COUNT(*) FROM main.usage AS a LEFT JOIN temp.ocu_usage_before AS b '
            'ON b.message_id=a.message_id WHERE b.message_id IS NULL').fetchone()[0]
        changed = self._db.execute(
            'SELECT COUNT(*) FROM main.usage AS a JOIN temp.ocu_usage_before AS b '
            'ON b.message_id=a.message_id WHERE ' + comparison).fetchone()[0]
        return added, changed

    def count(self):
        if not self.ledger.is_file():
            return 0
        if self._use_state or self._db is None:
            with closing(core.readonly(self.ledger)) as db:
                return db.execute('SELECT COUNT(*) FROM usage').fetchone()[0]
        return self._db.execute('SELECT COUNT(*) FROM main.usage').fetchone()[0]

    def close(self):
        if self._db is not None:
            self._db.close()
            self._db = None
        self._ready = False
        self._before = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()
