"""Bounded, consistent ledger backups, verification, and explicit restore."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
from uuid import uuid4

from . import core


BACKUP_FORMAT = 'ocusage-ledger-backup'
BACKUP_VERSION = 1
_BACKUP_METADATA = '_ocusage_backup'
_COUNTED_TABLES = ('usage', 'message_sources', 'session_meta', 'reference_costs')


def _backup_folder(home):
    folder = Path(home)/'backups'
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        raise ValueError('备份目录不可用')
    return folder


def _sidecar(path):
    return Path(path).with_suffix('.json')


def _require_regular(path, label):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f'{label}必须是普通文件')


def _validate_backup(path):
    _require_regular(path, '备份文件')
    sidecar = _sidecar(path)
    if sidecar.exists() or sidecar.is_symlink():
        _require_regular(sidecar, '备份配置')


def backups(home):
    folder = _backup_folder(home)
    entries = sorted(folder.glob('auto-*.db'), reverse=True)
    for path in entries:
        _validate_backup(path)
    return entries


def _temporary(folder, prefix, suffix):
    fd, name = tempfile.mkstemp(prefix=prefix, suffix=suffix, dir=folder)
    os.close(fd)
    return Path(name)


def _cleanup(paths):
    for path in paths:
        if path is None:
            continue
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def _sqlite_sidecars(path):
    return [Path(str(path) + suffix) for suffix in ('-wal', '-shm', '-journal')]


def _integrity_ok(connection):
    return [row[0] for row in connection.execute('PRAGMA integrity_check')] == ['ok']


def _table_columns(connection, table):
    return tuple(row[1] for row in connection.execute(f'PRAGMA table_info("{table}")'))


def _schema_ok(connection):
    """Require the columns used by OCU while allowing absent optional tables."""
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if 'usage' not in tables or _table_columns(connection, 'usage') != core.FIELDS:
        return False
    optional = {
        'message_sources': ('message_id', 'device_id', 'device_name'),
        'session_meta': ('session_id', 'title', 'directory', 'project',
                         'duration_min', 'time_created', 'time_updated', 'last_seen'),
        'reference_costs': ('message_id', 'cost_cny', 'source', 'calculated_at'),
    }
    return all(_table_columns(connection, table) == columns
               for table, columns in optional.items() if table in tables)


def _counts(connection):
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    return {
        table: connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
        if table in tables else 0
        for table in _COUNTED_TABLES
    }


def _json_temp(folder, prefix, value):
    path = _temporary(folder, prefix, '.tmp.json')
    try:
        with path.open('w', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
            stream.flush()
            os.fsync(stream.fileno())
    except Exception:
        _cleanup([path])
        raise
    return path


def _validate_metadata(metadata):
    if (not isinstance(metadata, dict)
            or metadata.get('format') != BACKUP_FORMAT
            or type(metadata.get('version')) is not int
            or metadata['version'] != BACKUP_VERSION
            or not isinstance(metadata.get('sha256'), str)
            or re.fullmatch(r'[0-9a-fA-F]{64}', metadata['sha256']) is None):
        raise ValueError('备份校验配置格式无效')
    counts = metadata.get('counts')
    if (not isinstance(counts, dict) or set(counts) != set(_COUNTED_TABLES)
            or any(type(counts[table]) is not int or counts[table] < 0 for table in _COUNTED_TABLES)):
        raise ValueError('备份记录数量配置无效')
    return dict(metadata, sha256=metadata['sha256'].lower(), counts=dict(counts))


def _read_sidecar(path):
    """Read legacy config-only sidecars and new checksum metadata sidecars."""
    sidecar = _sidecar(path)
    if not sidecar.exists() and not sidecar.is_symlink():
        return {}, None
    _require_regular(sidecar, '备份配置')
    try:
        config = json.loads(sidecar.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise ValueError(f'备份配置无法读取：{exc}') from exc
    if not isinstance(config, dict):
        raise ValueError('备份配置格式无效')
    if _BACKUP_METADATA not in config:
        return config, None
    return config, _validate_metadata(config[_BACKUP_METADATA])


def _sha256(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def verify_backup(path):
    """Return a read-only verification report; invalid backups never raise.

    New backups carry SHA256 and table counts in their JSON sidecar. Legacy
    backups without that metadata remain restorable after SQLite integrity,
    schema, and count validation.
    """
    path = Path(path)
    result = dict(path=str(path), ok=False, format=None, sha256=None,
                  checksum_ok=None, integrity_ok=None, schema_ok=None,
                  counts_ok=None, counts={}, error=None)
    try:
        _require_regular(path, '备份文件')
        if not path.exists():
            raise ValueError('备份文件不存在')
        _, metadata = _read_sidecar(path)
        result['format'] = 'sha256' if metadata is not None else 'legacy'

        actual = _sha256(path)
        result['sha256'] = actual
        if metadata is not None:
            result['checksum_ok'] = False
            if actual != metadata['sha256']:
                raise ValueError('备份 SHA256 校验和不匹配')
            result['checksum_ok'] = True

        with closing(core.readonly(path)) as connection:
            result['integrity_ok'] = False
            if not _integrity_ok(connection):
                raise ValueError('备份完整性检查失败')
            result['integrity_ok'] = True

            result['schema_ok'] = False
            if not _schema_ok(connection):
                raise ValueError('备份台账结构无效')
            result['schema_ok'] = True

            result['counts'] = _counts(connection)
            result['counts_ok'] = False
            if metadata is not None and result['counts'] != metadata['counts']:
                raise ValueError('备份记录数量与校验配置不一致')
            result['counts_ok'] = True

        # Detect a file replaced or modified while SQLite was inspecting it.
        after = _sha256(path)
        if after != actual:
            if metadata is not None:
                result['checksum_ok'] = False
            raise ValueError('备份在校验期间发生变化')
        result['sha256'] = after
        result['ok'] = True
    except (OSError, ValueError, TypeError, sqlite3.Error) as exc:
        result['error'] = str(exc)
    return result


# Short public spelling for callers that already use safety.backup/restore.
verify = verify_backup


def verify_all(home):
    # List directly so one malformed sidecar is reported as a failed backup
    # instead of preventing the rest of the batch from being checked.
    folder = _backup_folder(home)
    return [verify_backup(path) for path in sorted(folder.glob('auto-*.db'), reverse=True)]


def _require_verified(path):
    report = verify_backup(path)
    if not report['ok']:
        raise ValueError(f"备份验证失败，未恢复：{report['error'] or '未知错误'}")
    return report


def backup(home, reason, keep=None, protect=None):
    home = Path(home)
    ledger = home/'ledger.db'
    _require_regular(ledger, '台账文件')
    if not ledger.exists():
        return None
    config_path = home/'menu-config.json'
    config = {}
    if config_path.exists() or config_path.is_symlink():
        _require_regular(config_path, '菜单配置')
        config = json.loads(config_path.read_text(encoding='utf-8'))
        if not isinstance(config, dict):
            raise ValueError('菜单配置格式无效')
    if keep is None:
        keep = config.get('backup_keep', 5)
    if type(keep) is not int or not 1 <= keep <= 50:
        raise ValueError('备份保留份数必须为 1–50')
    safe_reason = re.sub(r'[^A-Za-z0-9._-]+', '-', str(reason)).strip('.-') or 'backup'
    folder = _backup_folder(home)
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc)
    dest = folder/f"auto-{stamp:%Y%m%dT%H%M%S%fZ}-{safe_reason}-{uuid4().hex[:8]}.db"
    sidecar = _sidecar(dest)
    if dest.exists() or dest.is_symlink() or sidecar.exists() or sidecar.is_symlink():
        raise ValueError('备份目标已存在，未覆盖')
    temp_db = _temporary(folder, '.' + dest.name + '-', '.tmp.db')
    temp_json = None
    published_db = published_json = False
    try:
        counts = None
        with closing(core.readonly(ledger)) as source, closing(sqlite3.connect(temp_db)) as target:
            source.backup(target)
            target.commit()
            if not _integrity_ok(target) or not _schema_ok(target):
                raise ValueError('备份完整性或台账结构检查失败，已停止写入')
            counts = _counts(target)
        checksum = _sha256(temp_db)
        metadata = dict(format=BACKUP_FORMAT, version=BACKUP_VERSION,
                        sha256=checksum, counts=counts)
        # Keep the historical config snapshot in the same JSON sidecar. The
        # reserved metadata key is ignored by legacy config consumers.
        sidecar_value = dict(config)
        sidecar_value[_BACKUP_METADATA] = metadata
        temp_json = _json_temp(folder, '.' + sidecar.name + '-', sidecar_value)
        if dest.exists() or dest.is_symlink() or sidecar.exists() or sidecar.is_symlink():
            raise ValueError('备份目标已存在，未覆盖')
        os.replace(temp_db, dest)
        published_db = True
        os.replace(temp_json, sidecar)
        published_json = True
    except Exception:
        _cleanup([temp_db, temp_json, *_sqlite_sidecars(temp_db)])
        if published_db:
            _cleanup([dest])
        if published_json:
            _cleanup([sidecar])
        raise
    # Retention is deliberately after a complete, validated publication.
    old = backups(home)[max(1, keep):]
    if protect is not None:
        protected = Path(protect).resolve()
        old = [path for path in old if path.resolve() != protected]
    for path in old:
        _validate_backup(path)
    for path in old:
        path.unlink(missing_ok=True)
        _sidecar(path).unlink(missing_ok=True)
    return dest


def _ledger_is_corrupt(ledger):
    """Treat intact SQLite files with an unusable OCU schema as corrupt too."""
    try:
        with closing(core.readonly(ledger)) as connection:
            return not _integrity_ok(connection) or not _schema_ok(connection)
    except sqlite3.DatabaseError:
        return True


def _quarantine_corrupt(ledger, folder):
    """Preserve exact corrupt bytes before a restore replaces the ledger."""
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc)
    dest = folder/f"ledger-corrupt-{stamp:%Y%m%dT%H%M%S%fZ}-{uuid4().hex[:8]}.db"
    try:
        fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as target, ledger.open('rb') as source:
            shutil.copyfileobj(source, target)
            target.flush()
            os.fsync(target.fileno())
        shutil.copystat(ledger, dest)
        if _sha256(ledger) != _sha256(dest):
            raise ValueError('损坏台账隔离副本校验失败，未恢复')
    except Exception:
        _cleanup([dest])
        raise
    return dest


def _move_sidecars(ledger, folder, label):
    moved = []
    try:
        for sidecar in _sqlite_sidecars(ledger):
            _require_regular(sidecar, '台账临时文件')
            if not sidecar.exists():
                continue
            dest = folder/f'{label}{sidecar.name[len(ledger.name):]}'
            if dest.exists() or dest.is_symlink():
                raise ValueError('台账临时文件隔离目标已存在，未覆盖')
            os.replace(sidecar, dest)
            moved.append((sidecar, dest))
    except Exception:
        for source, dest in reversed(moved):
            try:
                os.replace(dest, source)
            except OSError:
                pass
        raise
    return moved


def _restore_sidecars(moved):
    for source, dest in reversed(moved):
        os.replace(dest, source)


def _selected_backup(home, selected):
    entries = backups(home)
    folder = (Path(home)/'backups').resolve()
    if selected is None:
        if not entries:
            raise ValueError('没有可用的自动备份')
        return entries[0]
    selected = Path(selected)
    if (selected.is_symlink() or not selected.is_file()
            or selected.parent.resolve() != folder
            or selected.name not in {path.name for path in entries}):
        raise ValueError('只能恢复当前工作目录列出的自动备份')
    return selected


def restore(home, selected):
    """Restore after explicit user confirmation; quarantine a corrupt current ledger.

    The selected backup is fully verified and copied in memory before the
    current ledger is backed up or quarantined. Checksum mismatches and all
    other validation failures stop before any workspace write.
    """
    home = Path(home)
    selected = _selected_backup(home, selected)
    report = _require_verified(selected)
    with closing(sqlite3.connect(':memory:')) as saved:
        with closing(core.readonly(selected)) as source:
            source.backup(saved)
        saved.commit()
        if _sha256(selected) != report['sha256']:
            raise ValueError('备份在恢复过程中发生变化，未恢复')
        if not _integrity_ok(saved) or not _schema_ok(saved):
            raise ValueError('恢复副本完整性或台账结构检查失败，未写入')
        if _counts(saved) != report['counts']:
            raise ValueError('恢复副本记录数量不一致，未写入')

        ledger = home/'ledger.db'
        _require_regular(ledger, '台账文件')
        folder = (home/'backups').resolve()
        folder.mkdir(parents=True, exist_ok=True)
        temp_db = _temporary(home, '.ledger-restore-', '.tmp.db')
        moved = []
        try:
            with closing(sqlite3.connect(temp_db)) as target:
                saved.backup(target)
                target.commit()
                if not _integrity_ok(target) or not _schema_ok(target):
                    raise ValueError('恢复副本完整性或台账结构检查失败，未写入')
                if _counts(target) != report['counts']:
                    raise ValueError('恢复副本记录数量不一致，未写入')
            if ledger.exists() and _ledger_is_corrupt(ledger):
                safety = _quarantine_corrupt(ledger, folder)
                label = safety.stem
            elif ledger.exists():
                safety = backup(home, 'before-restore', protect=selected)
                label = f'ledger-before-restore-{uuid4().hex}'
            else:
                safety = None
                label = f'ledger-before-restore-{uuid4().hex}'
            moved = _move_sidecars(ledger, folder, label)
            try:
                os.replace(temp_db, ledger)
            except Exception:
                _restore_sidecars(moved)
                moved = []
                raise
            return safety
        finally:
            # Sidecars from a successful restore remain quarantined beside the
            # safety backup; failed publishes roll them back above.
            _cleanup([temp_db, *_sqlite_sidecars(temp_db)])


def _quote_identifier(name):
    return '"' + name.replace('"', '""') + '"'


def _logical_digest(connection):
    """Hash schema and ordered row values to compare a drill restore."""
    digest = hashlib.sha256()
    schema = connection.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_master "
        "WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name")
    for row in schema:
        digest.update(repr(row).encode('utf-8', 'surrogatepass'))
        digest.update(b'\n')
    tables = [row[0] for row in connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    for table in tables:
        columns = [row[1] for row in connection.execute(f'PRAGMA table_info({_quote_identifier(table)})')]
        quoted = [_quote_identifier(column) for column in columns]
        digest.update(repr((table, columns)).encode('utf-8', 'surrogatepass'))
        digest.update(b'\n')
        query = f"SELECT {','.join(quoted)} FROM {_quote_identifier(table)} ORDER BY {','.join(quoted)}"
        for row in connection.execute(query):
            digest.update(repr(tuple((type(value).__name__, value) for value in row)).encode('utf-8', 'surrogatepass'))
            digest.update(b'\n')
    return digest.hexdigest()


def drill(home, selected=None):
    """Verify and restore a backup copy in an isolated temporary workspace."""
    home = Path(home)
    selected = _selected_backup(home, selected)
    report = _require_verified(selected)
    with tempfile.TemporaryDirectory(prefix='ocusage-restore-drill-') as temporary:
        workspace = Path(temporary)/'workspace'
        backup_folder = workspace/'backups'
        backup_folder.mkdir(parents=True)
        copied = backup_folder/selected.name
        shutil.copyfile(selected, copied)
        source_sidecar = _sidecar(selected)
        if source_sidecar.exists() or source_sidecar.is_symlink():
            _require_regular(source_sidecar, '备份配置')
            shutil.copyfile(source_sidecar, _sidecar(copied))
        copied_report = _require_verified(copied)
        if copied_report['counts'] != report['counts']:
            raise ValueError('恢复演练备份副本数量不一致')

        # A deliberately different current ledger proves the temporary restore
        # actually replaces data instead of merely opening the backup.
        fixture = dict(zip(core.FIELDS, (
            'restore-drill-fixture', 'restore-drill-session', 1000,
            'drill', 'drill-model', 999999, 1, 0, 0, 0, 0.0)))
        core.store([fixture], workspace/'ledger.db')
        safety = restore(workspace, copied)
        with closing(core.readonly(copied)) as source, closing(core.readonly(workspace/'ledger.db')) as restored:
            source_digest = _logical_digest(source)
            restored_digest = _logical_digest(restored)
            restored_counts = _counts(restored)
        if restored_counts != report['counts']:
            raise ValueError('恢复演练后的记录数量与备份不一致')
        if restored_digest != source_digest:
            raise ValueError('恢复演练后的台账内容与备份不一致')
        return dict(ok=True, backup=selected.name, format=report['format'],
                    counts=restored_counts,
                    safety_backup=Path(safety).name if safety else None,
                    checks=dict(backup_verified=True, restore_completed=True,
                                counts_match=True, content_match=True),
                    temporary_workspace_removed=True)


# Descriptive alias for script and integration callers.
restore_drill = drill
