"""Local-only OpenCode usage collection and snapshot aggregation."""
import argparse
from contextlib import closing, nullcontext
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import tempfile
from datetime import datetime, timezone

from . import files
from .paths import local_path
from .workspace import current

FIELDS = ("message_id", "session_id", "created_ms", "provider", "model", "input", "output", "reasoning", "cache_read", "cache_write", "cost")
COUNTS = ("input", "output", "reasoning", "cache_read", "cache_write")
SQLITE_MAX_INT = (1 << 63) - 1
# Leave headroom for the largest supported report timezone (UTC+14) so
# datetime.fromtimestamp() cannot overflow at the upper boundary.
MAX_TIMESTAMP_MS = 253402250399999  # 9999-12-31 09:59:59.999 UTC
DEFAULT_DB = Path.home() / ".local/share/opencode/opencode.db"


def _default_ledger():
    """Resolve only on first use; the menu must keep the workspace it locked."""
    global DEFAULT_LEDGER
    if 'DEFAULT_LEDGER' not in globals():
        DEFAULT_LEDGER = current() / 'ledger.db'
    return DEFAULT_LEDGER


def __getattr__(name):
    if name == 'DEFAULT_LEDGER':
        return _default_ledger()
    raise AttributeError(name)


def connect(path):
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE IF NOT EXISTS usage (message_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, created_ms INTEGER NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL, input INTEGER NOT NULL, output INTEGER NOT NULL, reasoning INTEGER NOT NULL, cache_read INTEGER NOT NULL, cache_write INTEGER NOT NULL, cost REAL NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS message_sources (message_id TEXT, device_id TEXT, device_name TEXT NOT NULL, PRIMARY KEY(message_id,device_id))")
    c.execute("CREATE INDEX IF NOT EXISTS usage_model_date ON usage(provider,model,created_ms DESC,message_id DESC)")
    c.execute("CREATE INDEX IF NOT EXISTS usage_date ON usage(created_ms DESC)")
    c.execute("CREATE INDEX IF NOT EXISTS usage_session ON usage(session_id)")
    c.execute("CREATE INDEX IF NOT EXISTS source_device ON message_sources(device_id,message_id)")
    return c


def metadata_schema(c):
    c.execute("CREATE TABLE IF NOT EXISTS session_meta (session_id TEXT PRIMARY KEY, title TEXT, directory TEXT, project TEXT, duration_min REAL, time_created INTEGER, time_updated INTEGER, last_seen INTEGER)")


def merge_metadata(db, sid, title, project, updated, *, local=False, created=None, seen=None):
    old = db.execute('SELECT title,project,time_updated FROM session_meta WHERE session_id=?', (sid,)).fetchone()
    old = old or (None, None, None)
    newer = (updated or 0) > (old[2] or 0)
    values = tuple(v if v and (newer or not old[i]) else old[i] for i, v in enumerate((title, project)))
    if local and values == old[:2] and updated == old[2] and old[2] is not None:
        if db.execute('SELECT 1 FROM session_meta WHERE session_id=? AND directory IS ? AND time_created IS ?',
                      (sid, project, created)).fetchone():
            return False
    db.execute('''INSERT INTO session_meta(session_id,title,project,time_updated,directory,time_created,last_seen)
                  VALUES (?,?,?,?,?,?,?) ON CONFLICT(session_id) DO UPDATE SET
                  title=excluded.title, project=excluded.project, time_updated=excluded.time_updated,
                  directory=coalesce(excluded.directory,directory),time_created=coalesce(time_created,excluded.time_created),
                  last_seen=coalesce(excluded.last_seen,last_seen)''',
               (sid, *values, max(updated or 0, old[2] or 0), project if local else None, created, seen))
    return values != old[:2]


def _merged_usage(row, old):
    """Session, provider and model must match; retries can move creation time."""
    values = tuple(row[k] for k in FIELDS[1:])
    if old is None:
        return values
    if old[0] != values[0] or old[2:4] != values[2:4]:
        return None
    return (values[0], max(values[1], old[1]), *values[2:4],
            *tuple(max(n, p) for n, p in zip(values[4:], old[4:])))


def compare(row, old):
    """Classify one validated row against a stored row without its message ID."""
    if old is None:
        return 'added'
    values = _merged_usage(row, old)
    if values is None:
        return 'conflicts'
    return 'updated' if values != old else 'same'


def readonly(path):
    path = local_path(path).resolve()
    if not path.is_file():
        raise ValueError(f"数据库不存在: {path}")
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        connection.execute('SELECT name FROM sqlite_master LIMIT 1').fetchone()
        return connection
    except sqlite3.Error as exc:
        connection.close()
        from .wsl_sqlite import needs_windows_snapshot, windows_snapshot
        if needs_windows_snapshot(path, exc):
            return windows_snapshot(path)
        raise


def finite_number(value):
    """Return whether value is a finite built-in number without leaking OverflowError."""
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except (OverflowError, TypeError):
        return False


def validate(row):
    if not isinstance(row, dict) or set(row) != set(FIELDS):
        raise ValueError("记录字段不符合快照格式")
    for field in ("message_id", "session_id", "provider", "model"):
        if not isinstance(row[field], str) or not row[field]:
            raise ValueError(f"无效字段: {field}")
    for field in ("created_ms", *COUNTS):
        if type(row[field]) is not int or row[field] < 0:
            raise ValueError(f"无效字段: {field}")
    if row["created_ms"] > MAX_TIMESTAMP_MS:
        raise ValueError("无效字段: created_ms")
    if any(row[field] > SQLITE_MAX_INT for field in COUNTS):
        raise ValueError("token 计数超出支持范围")
    if not finite_number(row["cost"]) or row["cost"] < 0 or (type(row["cost"]) is int and row["cost"] > SQLITE_MAX_INT):
        raise ValueError("无效费用")
    return row


def source_rows(path, since=None):
    with source_connection(path) as c:
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not tables.intersection({"message", "session_message"}):
            raise ValueError("未识别的 OpenCode 数据库结构")
        rows = {}
        # V2 takes precedence over V1 for the same message.
        for table in ("message", "session_message"):
            if table not in tables:
                continue
            where = " WHERE type = 'assistant'" if table == "session_message" else " WHERE json_extract(data, '$.role') = 'assistant'"
            params = ()
            if since is not None:
                where += ' AND (time_updated>=? OR time_created>=? OR time_updated IS NULL)'
                params = (since, since)
            for mid, sid, created, raw in c.execute(f"SELECT id, session_id, time_created, data FROM {table}" + where, params):
                data = json.loads(raw)
                model = data.get("model") or {}
                tokens = data.get("tokens") or {}
                cache = tokens.get("cache") or {}
                row = dict(message_id=mid, session_id=sid, created_ms=(data.get("time") or {}).get("created") or created,
                           provider=data.get("providerID") or model.get("providerID") or "unknown",
                           model=data.get("modelID") or model.get("id") or "unknown",
                           input=tokens.get("input") or 0, output=tokens.get("output") or 0,
                           reasoning=tokens.get("reasoning") or 0, cache_read=cache.get("read") or 0,
                           cache_write=cache.get("write") or 0, cost=data.get("cost") or 0.0)
                rows[mid] = validate(row)
        return list(rows.values())


def source_connection(source):
    """Borrow an open source connection, or own a short-lived read-only one."""
    return nullcontext(source) if isinstance(source, sqlite3.Connection) else closing(readonly(source))


def existing_usage(db, ids):
    keys = list(ids)
    for start in range(0, len(keys), 800):
        batch = keys[start:start+800]
        sql = 'SELECT ' + ','.join(FIELDS) + ' FROM usage WHERE message_id IN (' + ','.join('?' for _ in batch) + ')'
        for row in db.execute(sql, batch):
            yield row[0], row[1:]


def store(rows, ledger, sources=None, connection=None, *, existing=None):
    with (nullcontext(connection) if connection is not None else closing(connect(ledger))) as c, (nullcontext() if connection is not None else c):
        if existing is None:
            keys = {validate(r)['message_id'] for r in rows} | set(sources or {})
            existing = dict(existing_usage(c, keys))
        has_reference_costs = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='reference_costs'").fetchone() is not None
        for row in rows:
            validate(row)
            mid = row["message_id"]
            old = existing.get(mid)
            values = _merged_usage(row, old)
            if values is None:
                raise ValueError(f"消息存在不兼容变化，未写入: {mid}")
            if values != old:
                if old is not None and has_reference_costs:
                    # The frozen estimate described the previous usage values.
                    c.execute("DELETE FROM reference_costs WHERE message_id=? AND source NOT IN ('手动覆盖','锁定总费用')", (mid,))
                c.execute("INSERT OR REPLACE INTO usage VALUES (" + ",".join("?" for _ in FIELDS) + ")", (mid, *values))
            existing[mid] = values
        for mid, devices in (sources or {}).items():
            if mid not in existing:
                raise ValueError("来源关联了不存在的消息")
            for device in devices:
                if not isinstance(device, dict) or not all(isinstance(device.get(k), str) and device[k].strip() for k in ("id", "name")):
                    raise ValueError("设备来源字段无效")
                c.execute("INSERT INTO message_sources VALUES (?,?,?) ON CONFLICT(message_id,device_id) DO UPDATE SET device_name=excluded.device_name WHERE device_name<>excluded.device_name", (mid, device["id"], device["name"]))
    return len(rows)


def collect(db, ledger, device_id=None, device_name=None, *, incremental=False):
    if incremental and isinstance(db, sqlite3.Connection):
        return _collect_recent(db, ledger, device_id, device_name)
    rows = source_rows(db)
    sources = {r["message_id"]: [{"id": device_id, "name": device_name or device_id}] for r in rows} if device_id else None
    return store(rows, ledger, sources)


def _collect_recent(source, ledger, device, name):
    """Use the source update clock with overlap. Reconcile all rows at least daily."""
    from .maintenance import db_stamp
    tables = [r[0] for r in source.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN ('message','session_message')")]
    path = source.execute('PRAGMA database_list').fetchone()[2]
    if not path or len(tables) != 1 or not device:
        return collect(source, ledger, device, name)
    table = tables[0]
    has_clock = any(r[1] == 'time_updated' for r in source.execute(f'PRAGMA table_info({table})'))
    now = int(datetime.now(timezone.utc).timestamp()*1000)
    stamp = db_stamp(Path(path))
    identity = content_hash(dict(device=device,name=name,path=path,table=table,inode=(stamp[0] or ())[:2]))
    state = content_hash(dict(files=stamp))
    previous = None
    if Path(ledger).is_file():
        with closing(readonly(ledger)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='collection_cursor'").fetchone():
                previous = db.execute('SELECT full_ms,checkpoint,stamp FROM collection_cursor WHERE identity=?', (identity,)).fetchone()
    recent = previous and 0 <= now-previous[0] < 86400000
    if recent and previous[2] == state and stamp[0] and not stamp[1]:
        return 0
    clock = source.execute(f'SELECT max(time_updated) FROM {table}').fetchone()[0] if has_clock else None
    since = previous[1]-300000 if recent and type(clock) is int and previous[1] <= clock else None
    rows = source_rows(source, since)
    sources = {r['message_id']:[dict(id=device,name=name or device)] for r in rows}
    with closing(connect(ledger)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS collection_cursor(identity TEXT PRIMARY KEY,full_ms INTEGER,checkpoint INTEGER,stamp TEXT)')
        count = store(rows, ledger, sources, connection=db)
        db.execute('INSERT OR REPLACE INTO collection_cursor VALUES(?,?,?,?)',
                   (identity, previous[0] if since is not None else now, min(now,clock) if type(clock) is int else now, state))
    return count


def import_legacy(path, ledger):
    with closing(readonly(path)) as c:
        rows = [validate(dict(zip(FIELDS, row))) for row in c.execute("SELECT " + ",".join(FIELDS) + " FROM usage")]
    return store(rows, ledger)


def atomic_json(path, data, *, compress=False):
    writer = files.atomic_gzip_output if compress else files.atomic_output
    with writer(Path(path).expanduser()) as f:
        json.dump(data, f, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def atomic_bytes(path, data):
    """Atomically replace a file with exact bytes, preserving the original on failure."""
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.' + path.name + '-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def content_hash(data):
    """Hash payload rather than transport timestamps; compatible with old snapshots."""
    payload = {k: v for k, v in data.items() if k not in {'exported_at', 'content_hash'}}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False,
                                     allow_nan=False, separators=(',', ':')).encode('utf-8')).hexdigest()


def export_data(ledger, device, device_name=None, include_metadata=False, local_only=False):
    """Build the intended snapshot independently of the destination's reuse policy."""
    if not device.strip():
        raise ValueError("设备名不能为空")
    with closing(readonly(ledger)) as c:
        rows = [dict(zip(FIELDS, r)) for r in c.execute("SELECT " + ",".join(FIELDS) + " FROM usage ORDER BY message_id")]
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        sources = {}
        if "message_sources" in tables:
            for mid, did, name in c.execute("SELECT message_id,device_id,device_name FROM message_sources ORDER BY message_id,device_id"):
                sources.setdefault(mid, []).append({"id": did, "name": device_name if did == device and device_name else name})
        # Do not relabel unattributed historical messages as the exporting machine.
        sessions = [dict(zip(("session_id", "title", "project", "time_updated"), r)) for r in c.execute("SELECT session_id,title,project,time_updated FROM session_meta ORDER BY session_id")] if include_metadata and "session_meta" in tables else []
    if local_only:
        rows = [r for r in rows if any(d['id'] == device for d in sources.get(r['message_id'], []))]
        mids = {r['message_id'] for r in rows}
        sources = {mid: ds for mid, ds in sources.items() if mid in mids}
    sids = {r['session_id'] for r in rows}
    sessions = [s for s in sessions if s['session_id'] in sids]
    data = {"format": "ocusage-snapshot", "version": 2, "device": device,
                       "device_name": device_name or device, "sources": sources, "sessions": sessions,
                       "exported_at": datetime.now(timezone.utc).isoformat(), "records": rows}
    data['content_hash'] = content_hash(data)
    return data


def _aliases(first, second):
    if first.resolve() == second.resolve():
        return True
    try:
        return first.samefile(second)  # Also catches hard links.
    except FileNotFoundError:
        return False


def _aliases_ledger(target, ledger):
    if _aliases(target, ledger):
        return True
    for suffix in ('-wal', '-shm', '-journal'):
        if _aliases(target, Path(str(ledger) + suffix)):
            return True
        # A side file may not exist yet, and its database may have another name.
        if target.name.lower().endswith(suffix) and _aliases(target.parent / target.name[:-len(suffix)], ledger):
            return True
    return False


def export_target(ledger, dest):
    dest = Path(dest).expanduser()
    if _aliases_ledger(dest.resolve(), local_path(ledger).resolve()):
        raise ValueError(f'输出不能覆盖台账或其 SQLite 事务文件：{dest}')
    return dest


def export(ledger, device, dest, device_name=None, include_metadata=False, local_only=False):
    dest = export_target(ledger, dest)
    data = export_data(ledger, device, device_name, include_metadata, local_only)
    if not (dest.is_file() and _matches_export(dest, data['content_hash'])):
        atomic_json(dest, data, compress=dest.suffix.lower() == '.gz')
    return len(data['records'])


def valid_export_time(value):
    try:
        return datetime.fromisoformat(value).tzinfo is not None
    except (TypeError, ValueError):
        return False


def _matches_export(path, digest):
    """Reuse a publication only with a usable timestamp and a verified digest."""
    try:
        previous = _load_snapshot_json(path)
        return (previous.get('content_hash') == digest and
                valid_export_time(previous.get('exported_at')) and
                content_hash(previous) == digest)
    except files.GzipLimitError:
        raise  # Don't replace an existing publication that exceeds our read budget.
    except (OSError, ValueError, TypeError):
        return False


def _load_snapshot_json(path):
    path = Path(path).expanduser()
    text = files.read_gzip_text(path) if path.suffix.lower() == '.gz' else path.read_text(encoding='utf-8')
    try:
        data = json.loads(text)
    except RecursionError as exc:
        raise ValueError(f'快照嵌套过深: {path}') from exc
    if not isinstance(data, dict):
        raise ValueError(f'快照格式无效: {path}')
    return data


def read_snapshot(path):
    """Read and validate one complete input before previewing or writing it."""
    data = _load_snapshot_json(path)
    if data.get('format') != 'ocusage-snapshot' or type(data.get('version')) is not int or data['version'] not in (1, 2) or not isinstance(data.get('device'), str) or not data['device'].strip() or not isinstance(data.get('records'), list):
        raise ValueError(f'快照格式无效: {path}')
    mids = set()
    for row in data['records']:
        validate(row)
        if row['message_id'] in mids:
            raise ValueError(f"快照中消息 ID 重复: {row['message_id']}")
        mids.add(row['message_id'])
    sources = data.get('sources', {})
    if not isinstance(sources, dict):
        raise ValueError('设备来源格式无效')
    for mid, devices in sources.items():
        if mid not in mids or not isinstance(devices, list):
            raise ValueError('设备来源格式无效')
        for device in devices:
            if not isinstance(device, dict) or not all(isinstance(device.get(k), str) and device[k].strip() for k in ('id', 'name')):
                raise ValueError('设备来源字段无效')
    sessions = data.get('sessions', [])
    if not isinstance(sessions, list) or any(not isinstance(s, dict) or not isinstance(s.get('session_id'), str) or not all(isinstance(s.get(k), (str, type(None))) for k in ('title', 'project')) for s in sessions):
        raise ValueError('会话信息格式无效')
    if any(s.get('time_updated') is not None and
           (type(s['time_updated']) is not int or not 0 <= s['time_updated'] <= MAX_TIMESTAMP_MS)
           for s in sessions):
        raise ValueError('会话更新时间无效')
    return data


def verified_snapshot(path):
    """Check declared hashes on intake, preserving older files without a hash."""
    data = read_snapshot(path)
    if 'content_hash' in data and data['content_hash'] != content_hash(data):
        raise ValueError(f'快照内容哈希无效：{Path(path).name}')
    return data


def aggregate(paths):
    return aggregate_snapshots(verified_snapshot(path) for path in paths)


def aggregate_snapshots(snapshots):
    merged, conflicts = {}, set()
    for snapshot in snapshots:
        for row in snapshot['records']:
            mid = row["message_id"]
            old = merged.get(mid)
            if old is not None and old != row:
                values = _merged_usage(row, tuple(old[k] for k in FIELDS[1:]))
                if values is None:
                    conflicts.add(mid)
                    continue
                row = dict(zip(FIELDS, (mid, *values)))
            merged[mid] = row
    # Never silently pick one version of a conflicting message.
    return [r for k, r in merged.items() if k not in conflicts], sorted(conflicts)


def report(paths, dest, include_csv=False):
    """Use the same report engine and effective pricing inputs as the interactive workflow."""
    from . import dashboard
    from .reference_costs import refresh as refresh_costs
    from .reporting import stage_report_settings
    dest = Path(dest).expanduser()
    paths = [Path(path).expanduser() for path in paths]
    outputs = [dest, dest.with_suffix('.md'), dest.with_suffix('.txt')]
    if include_csv:
        outputs.extend(dest.with_name(name) for name in ('total.csv', 'reference-costs.csv'))
    live_ledger = _default_ledger()
    for output in outputs:
        if _aliases_ledger(output.resolve(), live_ledger):
            raise ValueError(f'报表输出不能覆盖台账或其 SQLite 事务文件：{output}')
        if any(_aliases(output, path) for path in paths):
            raise ValueError(f'报表输出不能覆盖输入快照：{output}')
    snapshots = [verified_snapshot(path) for path in paths]
    rows, conflicts = aggregate_snapshots(snapshots)
    valid = {r['message_id'] for r in rows}
    workspace = live_ledger.parent
    with tempfile.TemporaryDirectory(prefix='ocu-report-') as folder:
        ledger = Path(folder)/'ledger.db'
        from .sync import merge_snapshot
        store([], ledger)
        for data in snapshots:
            selected = [r for r in data['records'] if r['message_id'] in valid]
            sids = {r['session_id'] for r in selected}
            filtered = dict(data, records=selected,
                sources={mid: ds for mid, ds in data.get('sources', {}).items() if mid in valid},
                sessions=[s for s in data.get('sessions', []) if s['session_id'] in sids])
            merge_snapshot(filtered, ledger, data.get('device_name'))
        settings = stage_report_settings(workspace, Path(folder))
        refresh_costs(ledger, workspace, settings)
        dashboard.render(ledger, dest, include_csv=include_csv, warnings=[f'存在 {len(conflicts)} 条消息冲突，已从本报告排除；请核对源快照。'] if conflicts else [])
    return len(rows), conflicts


def main():
    from .terminal import configure_output
    configure_output()
    p = argparse.ArgumentParser(description="本地 OpenCode 用量快照工具")
    from . import __version__
    p.add_argument("--version", action="version", version=f"ocusage {__version__}")
    sub = p.add_subparsers(dest="command", required=True)
    for name in ('sync', 'status', 'doctor', 'init', 'schedule'):
        command = sub.add_parser(name)
        command.add_argument('--json', action='store_true', help='输出 JSON，适合脚本')
        if name == 'sync':
            command.add_argument('--no-open', action='store_true', help='不打开浏览器')
        if name == 'init':
            command.add_argument('--device-name')
            command.add_argument('--db', type=Path)
            command.add_argument('--exchange', type=Path)
        if name == 'schedule':
            command.add_argument('--output', type=Path, required=True, help='生成任务文件，不注册任务')
    c = sub.add_parser("collect")
    c.add_argument("--db", type=Path)
    c.add_argument("--ledger", type=Path)
    e = sub.add_parser("export")
    e.add_argument("--ledger", type=Path)
    e.add_argument("--device", required=True)
    e.add_argument("--output", type=Path, required=True, help='输出快照路径，例如 usage.snapshot.json 或 usage.snapshot.json.gz（gzip 压缩）')
    e.add_argument('--usage-only', action='store_true', help='仅导出用量和来源，不含标题/项目；默认完整合并导出，含隐私')
    i = sub.add_parser("import-legacy", help="导入原 ocstats 台账（只读）")
    i.add_argument("source", type=Path)
    i.add_argument("--ledger", type=Path)
    r = sub.add_parser("report")
    r.add_argument("snapshots", nargs="+", type=Path, help='输入快照，例如 usage.snapshot.json 或 usage.snapshot.json.gz（可混用）')
    r.add_argument("--output", type=Path, default=Path("report.html"))
    r.add_argument('--csv', action='store_true', help='额外导出用量及参考费用 CSV')
    b = sub.add_parser("backup", help="列出、校验备份或在临时目录执行恢复演练")
    backup_commands = b.add_subparsers(dest="backup_command", required=True)
    for name, help_text in (
            ('list', '列出工作目录中的自动备份'),
            ('verify', '校验备份SHA256、完整性、结构和记录数量'),
            ('drill', '在临时工作目录中验证并恢复备份，不修改真实台账')):
        command = backup_commands.add_parser(name, help=help_text)
        command.add_argument('--workspace', type=Path, help='工作目录（默认当前OCU工作目录）')
        command.add_argument('--json', action='store_true', help='输出 JSON，适合脚本')
        if name in ('verify', 'drill'):
            command.add_argument('selected', nargs='?', type=Path,
                                 help='备份路径；默认校验全部或演练最新备份')
    a = p.parse_args()
    try:
        if a.command in {'sync', 'status', 'doctor', 'init', 'schedule'}:
            from .automation import run
            run(a)
            return
        from .locking import workspace_lock
        lock = nullcontext()
        if hasattr(a, 'ledger'):
            a.ledger = a.ledger.expanduser() if a.ledger is not None else _default_ledger()
            lock = workspace_lock(a.ledger.parent)
        with lock:
            _run_command(a)
    except (ValueError, OSError, sqlite3.Error, json.JSONDecodeError) as exc:
        p.exit(1, f"错误: {exc}\n")


def _run_backup_command(a):
    from . import safety
    workspace = a.workspace.expanduser() if a.workspace is not None else _default_ledger().parent
    if a.backup_command == 'list':
        entries = safety.backups(workspace)
        result = dict(ok=True, workspace=str(workspace), backups=[
            dict(name=path.name, path=str(path), size=path.stat().st_size,
                 compression='gzip' if path.suffix == '.gz' else 'none')
            for path in entries])
    elif a.backup_command == 'verify':
        if a.selected is None:
            reports = safety.verify_all(workspace)
            if not reports:
                reports = []
                result = dict(ok=False, workspace=str(workspace), backups=reports,
                              error='没有可校验的自动备份')
            else:
                result = dict(ok=all(item['ok'] for item in reports),
                              workspace=str(workspace), backups=reports)
        else:
            reports = [safety.verify_backup(a.selected)]
            result = dict(ok=reports[0]['ok'], workspace=str(workspace), backups=reports)
    else:
        try:
            result = safety.drill(workspace, a.selected)
        except (ValueError, OSError, sqlite3.Error) as exc:
            result = dict(ok=False, error=str(exc))

    if a.json:
        print(json.dumps(result, ensure_ascii=False))
    elif a.backup_command == 'list':
        print(f'自动备份 {len(result["backups"])} 份 · {workspace}')
        for index, item in enumerate(result['backups'], 1):
            print(f'[{index}] {item["name"]} · {item["size"]:,} 字节')
    elif a.backup_command == 'verify':
        for item in result['backups']:
            if item['ok']:
                counts = ', '.join(f'{table}={count}' for table, count in item['counts'].items())
                kind = 'SHA256' if item['checksum_ok'] else '旧版（无校验和）'
                print(f'校验通过 {item["path"]} · {kind} · {counts}')
            else:
                print(f'校验失败 {item["path"]} · {item["error"]}')
        if result.get('error'):
            print(result['error'])
    else:
        if result['ok']:
            counts = ', '.join(f'{table}={count}' for table, count in result['counts'].items())
            print(f'恢复演练成功 {result["backup"]} · {counts}')
        else:
            print(f'恢复演练失败 {result["error"]}')
    if not result['ok']:
        raise SystemExit(1)
    return result


def _run_command(a):
    if a.command == "collect":
        from .interaction import configuration, discover, identity
        config = configuration(a.ledger.parent)
        db = a.db if a.db is not None else discover(config)
        if db is None:
            raise ValueError('未找到 OpenCode 数据库；请用 --db PATH 指定')
        device = identity(config, a.ledger.parent, lambda _: False)
        print(f"采集 {collect(db, a.ledger, device, config.get('device_name', device))} 条；台账 {a.ledger}")
    elif a.command == "export":
        export(a.ledger, a.device, a.output, include_metadata=not a.usage_only)
        from .actions import export_summary
        print(export_summary(a.output, complete=not a.usage_only))
        print(f'快照 {a.output}')
    elif a.command == "import-legacy":
        print(f"导入 {import_legacy(a.source, a.ledger)} 条；台账 {a.ledger}")
    elif a.command == "backup":
        return _run_backup_command(a)
    else:
        count, conflicts = report(a.snapshots, a.output, include_csv=a.csv)
        print(f"报表 {a.output}：{count} 条；冲突 {len(conflicts)} 条")
        for mid in conflicts:
            print(f"冲突消息: {mid}")
        if conflicts:
            raise SystemExit(2)


if __name__ == "__main__":
    main()
