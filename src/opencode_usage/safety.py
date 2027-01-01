"""Bounded, consistent ledger backups, verification, and explicit restore."""
from collections import OrderedDict
from contextlib import closing, ExitStack
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import tempfile
from threading import Lock
from uuid import uuid4

from . import backup_gzip, core
from .interaction import compression_enabled


BACKUP_FORMAT = 'ocusage-ledger-backup'
BACKUP_VERSION = 1  # Plain .db metadata remains unchanged.
GZIP_BACKUP_VERSION = 2
_BACKUP_METADATA = '_ocusage_backup'
_COUNTED_TABLES = ('usage', 'message_sources', 'session_meta', 'reference_costs')
_AUTO_STEM = r'auto-[0-9]{8}T[0-9]{12}Z-[A-Za-z0-9_](?:[A-Za-z0-9._-]*[A-Za-z0-9_])?'
_PLAIN_NAME = re.compile(_AUTO_STEM + r'\.db')  # Pre-0.2.6 names didn't have a UUID.
_GZIP_NAME = re.compile(_AUTO_STEM + r'-[0-9a-f]{8}\.db\.gz')


def _redirects_path(info):
    # The Windows name-surrogate bit includes directory junctions (not reported
    # as symlinks on Python 3.9), but not ordinary OneDrive cloud placeholders.
    tag = getattr(info, 'st_reparse_tag', 0) or 0
    return stat.S_ISLNK(info.st_mode) or bool(tag & 0x20000000)


def _backup_folder(home):
    folder = Path(home)/'backups'
    try:
        info = folder.lstat()
    except FileNotFoundError:
        return folder
    if _redirects_path(info) or not stat.S_ISDIR(info.st_mode):
        raise ValueError('备份目录不可用')
    return folder


def _sidecar(path):
    return Path(path).with_suffix('.json')


def _require_regular(path, label):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if _redirects_path(info) or not stat.S_ISREG(info.st_mode):
        raise ValueError(f'{label}必须是普通文件')


def _validate_backup(path):
    _require_regular(path, '备份文件')
    _require_regular(_sidecar(path), '备份配置')


def _backup_paths(home):
    folder = _backup_folder(home)
    gz = (p for p in folder.glob('auto-*.db.gz') if _GZIP_NAME.fullmatch(p.name))
    return sorted([*folder.glob('auto-*.db'), *gz], reverse=True)


def backups(home):
    entries = _backup_paths(home)
    for path in entries:
        _validate_backup(path)
    return entries


def _archive_state(path):
    """Only a detached SQLite image is safe for immutable reads or pruning."""
    wal, shm, journal = _sqlite_sidecars(path)
    state = []
    for item in (path, _sidecar(path), wal, shm, journal):
        try:
            s = item.lstat()
        except FileNotFoundError:
            state.append(None)
            continue
        if _redirects_path(s) or not stat.S_ISREG(s.st_mode):
            raise ValueError(f'备份及其配套文件必须是普通文件：{item.name}')
        if s.st_size and item in (wal, journal):
            raise ValueError(f'备份有非空 WAL 或回滚日志，不能作为独立的 SQLite 副本：{item.name}')
        state.append((s.st_dev, s.st_ino, s.st_mode, s.st_size, s.st_mtime_ns, s.st_ctime_ns))
    return tuple(state)


def _cleanup(paths):
    for path in paths:
        if path is None:
            continue
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def _cleanup_publication(created):
    """Roll back our detached files, not a substituted pair or attached journal."""
    if not created:
        return
    try:
        state = _archive_state(created[0][0])
    except (OSError, ValueError):
        return
    if any(state[len(created):]):  # Unexpected JSON beside a partial publish, WAL, etc.
        return
    owned = []
    for (path, original), now in zip(created, state):
        if now is not None:
            if not original[1] or now[:2] != original[:2]:
                return
            owned.append(path)
    _cleanup(owned)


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
        'price_locks': ('message_id','spec'),
        'price_changes': ('operation','message_id','usage_hash','before_value','after_value'),
        'price_history': ('id','stamp','kind','label','count','details','undone'),
        'collection_cursor': ('identity','full_ms','checkpoint','stamp'),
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


def _write_sidecar(path, value):
    data = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0), 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    return hashlib.sha256(data).hexdigest()  # Bind publication to the exact JSON we intended to write.


def _is_sha256(value):
    return isinstance(value, str) and re.fullmatch(r'[0-9a-fA-F]{64}', value) is not None


def _validate_metadata(metadata, compressed):
    if (not isinstance(metadata, dict)
            or metadata.get('format') != BACKUP_FORMAT
            or type(metadata.get('version')) is not int
            or metadata['version'] != (GZIP_BACKUP_VERSION if compressed else BACKUP_VERSION)
            or not _is_sha256(metadata.get('sha256'))):
        raise ValueError('备份校验配置格式无效')
    counts = metadata.get('counts')
    if (not isinstance(counts, dict) or set(counts) != set(_COUNTED_TABLES)
            or any(type(counts[table]) is not int or counts[table] < 0 for table in _COUNTED_TABLES)):
        raise ValueError('备份记录数量配置无效')
    metadata = dict(metadata, sha256=metadata['sha256'].lower(), counts=dict(counts))
    if compressed:
        if (metadata.get('compression') != 'gzip' or not _is_sha256(metadata.get('uncompressed_sha256'))
                or any(type(metadata.get(k)) is not int or metadata[k] <= 0 for k in ('bytes', 'uncompressed_bytes'))
                or not isinstance(metadata.get('filename'), str) or not _GZIP_NAME.fullmatch(metadata['filename'])):
            raise ValueError('gzip 备份校验配置格式无效')
        metadata['uncompressed_sha256'] = metadata['uncompressed_sha256'].lower()
    return metadata


def _read_sidecar(path):
    """Read legacy config-only sidecars and new checksum metadata sidecars."""
    sidecar = _sidecar(path)
    compressed = path.suffix.lower() == '.gz'
    if not sidecar.exists() and not sidecar.is_symlink():
        if compressed:
            raise ValueError('gzip 备份缺少配套的 .db.json 校验配置')
        return {}, None
    _require_regular(sidecar, '备份配置')
    try:
        config = json.loads(sidecar.read_text(encoding='utf-8'))
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError(f'备份配置无法读取：{exc}') from exc
    if not isinstance(config, dict):
        raise ValueError('备份配置格式无效')
    if _BACKUP_METADATA not in config:
        if compressed:
            raise ValueError('gzip 备份缺少配套的 v2 校验配置')
        return config, None
    metadata = _validate_metadata(config[_BACKUP_METADATA], compressed)
    if compressed and metadata['filename'] != path.name:
        raise ValueError('gzip 备份文件名与配套校验配置不匹配')
    return config, metadata


def _stream_sha256(stream, prefix=b''):
    digest = hashlib.sha256(prefix)
    for chunk in iter(lambda: stream.read(1024 * 1024), b''):
        digest.update(chunk)
    return digest.hexdigest()


def _sha256(path):
    with path.open('rb') as stream:
        return _stream_sha256(stream)


def _open_image(path):
    # Backup images are self-contained. Never create/consume an unverified
    # -wal or -shm beside an archive. Live ledgers still use core.readonly().
    return sqlite3.connect(path.resolve().as_uri() + '?mode=ro&immutable=1', uri=True)


def _verify_backup(path, image=None):
    """If requested, leave the exact verified SQLite bytes in a private stage file."""
    compressed = path.suffix.lower() == '.gz'
    result = dict(path=str(path), ok=False, format=None, sha256=None,
                  compression='gzip' if compressed else 'none', bytes=None,
                  checksum_ok=None, integrity_ok=None, schema_ok=None,
                  counts_ok=None, counts={}, error=None)
    try:
        stamp = _archive_state(path)
        _require_regular(path, '备份文件')
        if not path.exists():
            raise ValueError('备份文件不存在')
        _, metadata = _read_sidecar(path)
        result['format'] = 'sha256' if metadata is not None else 'legacy'
        result['bytes'] = path.stat().st_size
        if metadata is not None:
            result['checksum_ok'] = False
        if compressed:
            limit = backup_gzip.limit_bytes()
            backup_gzip.check_size(metadata['uncompressed_bytes'], limit)
            if result['bytes'] != metadata['bytes']:
                raise ValueError('gzip 备份文件字节数与声明不一致')

        actual = result['sha256'] = _sha256(path)
        if metadata is not None and actual != metadata['sha256']:
            raise ValueError('备份 SHA256 校验和不匹配')
        with ExitStack() as stack:
            if compressed:
                if image is None:
                    folder = stack.enter_context(tempfile.TemporaryDirectory(prefix='ocu-backup-verify-'))
                    image = Path(folder)/'image.db'
                digest = backup_gzip.expand(path, metadata['uncompressed_bytes'], limit, image)
                if digest != metadata['uncompressed_sha256'] or _sha256(image) != digest:
                    raise ValueError('备份 SQLite SHA256 校验和不匹配')
                result.update(uncompressed_sha256=digest, uncompressed_bytes=image.stat().st_size,
                              filename=metadata['filename'])
            elif image is not None:
                shutil.copyfile(path, image)
                if _sha256(image) != actual:
                    raise ValueError('备份在校验期间发生变化')
            if metadata is not None:
                result['checksum_ok'] = True
            result['integrity_ok'] = False
            connection = stack.enter_context(closing(_open_image(image or path)))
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

        if _archive_state(path) != stamp or (image is None and _sha256(path) != actual):
            if metadata is not None:
                result['checksum_ok'] = False
            raise ValueError('备份在校验期间发生变化')
        result['ok'] = True
    except (OSError, ValueError, TypeError, sqlite3.Error) as exc:
        result['error'] = str(exc)
    return result


def verify_backup(path):
    """Return a read-only report. Only plain .db can use the no-checksum legacy format."""
    return _verify_backup(Path(path))


# Short public spelling for callers that already use safety.backup/restore.
verify = verify_backup


def verify_all(home):
    # List directly so one malformed sidecar is reported as a failed backup
    # instead of preventing the rest of the batch from being checked.
    return [verify_backup(path) for path in _backup_paths(home)]


def _require_verified(path, image):
    report = _verify_backup(path, image)
    if not report['ok']:
        raise ValueError(f"备份验证失败，未恢复：{report['error'] or '未知错误'}")
    return report


def _portable_journal(connection):
    # Some SQLite builds cannot open a WAL-mode DB read-only without -wal/-shm.
    # Change only the private image, never the live or selected database.
    if connection.execute('PRAGMA journal_mode=DELETE').fetchone() != ('delete',):
        raise ValueError('无法生成不依赖 WAL 的独立台账副本')


def _snapshot(ledger, image, limit):
    image.touch(mode=0o600, exist_ok=False)
    with closing(core.readonly(ledger)) as source, closing(sqlite3.connect(image)) as target:
        if limit is not None:
            # Bind this preflight to the same read snapshot (including WAL) as
            # the backup API, before allocating an oversized temporary database.
            source.execute('BEGIN')
            pages = source.execute('PRAGMA page_count').fetchone()[0]
            backup_gzip.check_size(pages * source.execute('PRAGMA page_size').fetchone()[0], limit)
        source.backup(target)
        target.commit()
        _portable_journal(target)
    # Check the detached bytes we will actually publish, not a connection
    # which could still see uncheckpointed pages outside the main image.
    _archive_state(image)
    with closing(_open_image(image)) as saved:
        if not _integrity_ok(saved) or not _schema_ok(saved):
            raise ValueError('备份完整性或台账结构检查失败，已停止写入')
        return _counts(saved)


def _build_artifact(ledger, artifact, limit):
    image = artifact if limit is None else artifact.parent/'image.db'
    counts = _snapshot(ledger, image, limit)
    digest = _sha256(image)
    if limit is None:
        return dict(format=BACKUP_FORMAT, version=BACKUP_VERSION, sha256=digest, counts=counts)

    size = image.stat().st_size
    artifact.touch(mode=0o600, exist_ok=False)
    backup_gzip.compress(image, artifact, size, limit)
    metadata = dict(format=BACKUP_FORMAT, version=GZIP_BACKUP_VERSION, compression='gzip',
                    filename=artifact.name, sha256=_sha256(artifact), bytes=artifact.stat().st_size,
                    uncompressed_sha256=digest, uncompressed_bytes=size, counts=counts)
    # Reading the finished gzip through EOF validates its CRC and every byte of
    # the SQLite image already checked above. No second full-size temp DB here.
    if backup_gzip.expand(artifact, size, limit) != digest:
        raise ValueError('gzip 备份与 SQLite 副本的 SHA256 校验和不匹配，未发布')
    return metadata


# Only fully verified *positive* results enter this bounded, process-local LRU.
# A miss (including an edit, replacement or restart) confers no authority to prune.
_VERIFIED_KEEPERS = OrderedDict()
_KEEPER_LOCK = Lock()


def _rotation_fields(metadata):
    if metadata is None:
        return ()
    fields = (metadata['sha256'], tuple(metadata['counts'][table] for table in _COUNTED_TABLES))
    if metadata['version'] == GZIP_BACKUP_VERSION:
        fields += (metadata['bytes'], metadata['uncompressed_sha256'], metadata['uncompressed_bytes'])
    return fields


def _keeper_checksum(path, stamp, fields, verified=None):
    key = path.absolute(), stamp, fields
    with _KEEPER_LOCK:
        if verified is not None:
            _VERIFIED_KEEPERS[key] = verified
        checksum = _VERIFIED_KEEPERS.get(key)
        if checksum is not None:
            _VERIFIED_KEEPERS.move_to_end(key)
            if len(_VERIFIED_KEEPERS) > 128:
                _VERIFIED_KEEPERS.popitem(last=False)
        return checksum


def _rotation_candidate(path):
    """Cheap eligibility filter, NOT proof that this restore point is usable."""
    compressed = path.suffix == '.gz'
    if not (_GZIP_NAME if compressed else _PLAIN_NAME).fullmatch(path.name):
        return None
    try:
        datetime.strptime(path.name.split('-', 2)[1], '%Y%m%dT%H%M%S%fZ')
        stamp = _archive_state(path)
        if stamp[0] is None:
            return None
        _, metadata = _read_sidecar(path)
        if compressed:
            if metadata['filename'] != path.name or metadata['bytes'] != path.stat().st_size:
                return None
            backup_gzip.check_size(metadata['uncompressed_bytes'], backup_gzip.limit_bytes())
        if _unchanged(path, stamp):
            return stamp, _rotation_fields(metadata)
    except (OSError, ValueError):
        pass
    return None


def _verified_keeper(path, stamp, fields):
    checksum = _keeper_checksum(path, stamp, fields)
    if checksum is not None:
        # Stamps alone can't detect bit rot or same-stat replacements on all
        # filesystems (e.g. Windows ctime). Check the artifact bytes once; an
        # exact match plus the validated metadata needs no inflation/SQL scan.
        try:
            return _sha256(path) == checksum and _unchanged(path, stamp)
        except OSError:
            return False
    report = verify_backup(path)
    if not report['ok'] or not _unchanged(path, stamp):
        return False
    _keeper_checksum(path, stamp, fields, verified=report['sha256'])
    return True


def reuse_verified_backup(path):
    """Reuse a positive proof only for non-authoritative refresh checks.

    The process-local keeper cache is keyed by file identity, complete archive
    state, and validated metadata. A hit still hashes the artifact, but avoids
    another decompression and SQLite integrity/schema/count scan. Restore,
    drill, and explicit/batch verification deliberately bypass this shortcut.
    """
    path = Path(path)
    candidate = _rotation_candidate(path)
    if candidate is None:
        # A changed or malformed candidate must be reported by the normal
        # verifier rather than treated as a cache hit or silently trusted.
        return verify_backup(path)['ok']
    return _verified_keeper(path, *candidate)


def _unchanged(path, expected):
    try:
        return _archive_state(path) == expected
    except (OSError, ValueError):
        return False


def _only_pair_times_changed(before, after):
    # Ignore only mtime/ctime for this comparison. Both files must still be
    # regular, with the same device, inode, mode and size, and no journal churn.
    return (before[2:] == after[2:]
            and all(a is not None and b is not None and a[:4] == b[:4]
                    for a, b in zip(before[:2], after[:2])))


def _publication_state(path, digest, sidecar_digest, previous):
    """Prove a stable read of the exact staged bytes before authorizing pruning."""
    before = _archive_state(path)
    if before[0] is None or before[1] is None or any(before[2:]):
        raise ValueError('新备份文件对不完整或出现 SQLite 辅助文件，未清理旧备份')
    if not _only_pair_times_changed(previous, before):
        raise ValueError('新备份已被替换，或大小、权限、辅助文件已变，未清理旧备份')
    for _ in range(2):
        if _sha256(_sidecar(path)) != sidecar_digest:
            raise ValueError('新备份的配套 JSON 与写入副本不一致，未清理旧备份')
        if _sha256(path) != digest:
            raise ValueError('新备份文件的 SHA256 与写入副本不一致，未清理旧备份')
        after = _archive_state(path)
        if before == after:
            return after
        if not _only_pair_times_changed(before, after):
            raise ValueError('新备份在校验时被替换，或大小、权限、辅助文件已变，未清理旧备份')
        # A cloud provider can update attributes while reading an intact file.
        # Retry both hashes against the original pair, not against the last read.
        before = after
    raise ValueError('新备份的时间戳持续变化，无法完成稳定校验；请等待云盘同步完成后重试，未清理旧备份')


def _rotate(home, current, current_state, metadata, sidecar_digest, keep, protect):
    current_fields = _rotation_fields(metadata)
    _keeper_checksum(current, current_state, current_fields, verified=metadata['sha256'])
    paths = _backup_paths(home)
    if len(paths) <= keep:
        return
    protected = Path(protect).resolve() if protect is not None else None
    candidates = []
    for path in paths:
        if path != current:
            candidate = _rotation_candidate(path)
            if candidate is not None:
                candidates.append((path, *candidate))

    if all(p.resolve() == protected for p, _, _ in candidates[keep - 1:]):
        return  # There is no unprotected potential victim.
    retained = [(current, current_state, current_fields)]  # Protect the new publication, regardless of clock order.
    for index, (path, stamp, fields) in enumerate(candidates):
        if len(retained) + len(candidates) - index <= keep:
            return  # No deletion is possible; don't inflate any cold keepers just to count them.
        if len(retained) < keep:
            if _verified_keeper(path, stamp, fields):
                retained.append((path, stamp, fields))
        elif path.resolve() != protected and verify_backup(path)['ok']:
            # Give each prospective deletion a fresh check, and recheck the
            # keeper stamps and metadata after this potentially long operation.
            for i, (p, state, proof) in enumerate(retained):
                if _rotation_candidate(p) == (state, proof):
                    continue
                if p != current:
                    raise ValueError('备份在轮换期间发生变化，未继续清理旧备份')
                # Re-establish the current keeper against the original publication,
                # never a digest or sidecar supplied by a changed file on disk.
                state = _publication_state(p, metadata['sha256'], sidecar_digest, previous=state)
                retained[i] = (p, state, proof)
            if _rotation_candidate(path) != (stamp, fields):
                continue
            path.unlink()
            if stamp[1] is not None and _unchanged(path, (None, *stamp[1:])):
                _sidecar(path).unlink(missing_ok=True)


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
    compressed = compression_enabled(config, 'compress_backups')
    limit = backup_gzip.limit_bytes() if compressed else None
    safe_reason = re.sub(r'[^A-Za-z0-9._-]+', '-', str(reason)).strip('.-') or 'backup'
    folder = _backup_folder(home)
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc)
    suffix = '.db.gz' if compressed else '.db'
    dest = folder/f"auto-{stamp:%Y%m%dT%H%M%S%fZ}-{safe_reason}-{uuid4().hex[:8]}{suffix}"
    sidecar = _sidecar(dest)
    if any(_archive_state(dest)):
        raise ValueError('备份目标已存在，未覆盖')
    with tempfile.TemporaryDirectory(dir=folder, prefix='.ocu-backup-') as temporary:
        artifact = Path(temporary)/dest.name
        metadata = _build_artifact(ledger, artifact, limit)
        value = dict(config, **{_BACKUP_METADATA: metadata})
        sidecar_digest = _write_sidecar(_sidecar(artifact), value)
        if _read_sidecar(artifact)[0] != value:
            raise ValueError('备份校验配置与台账副本不一致，未发布')
        staged = _archive_state(artifact)
        # SQLite may leave an empty WAL or stale SHM in the private directory.
        # _archive_state already rejects uncheckpointed data; publish only the pair.
        if staged[0] is None or staged[1] is None:
            raise ValueError('临时备份文件对不完整，未发布')
        if any(_archive_state(dest)):
            raise ValueError('备份目标已存在，未覆盖')
        created = []
        try:
            os.replace(artifact, dest)
            created.append((dest, staged[0]))
            os.replace(_sidecar(artifact), sidecar)
            created.append((sidecar, staged[1]))
            current_state = _publication_state(dest, metadata['sha256'], sidecar_digest,
                                               staged[:2] + (None, None, None))
        except BaseException:
            _cleanup_publication(created)
            raise
    _rotate(home, dest, current_state, metadata, sidecar_digest, keep, protect)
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
    # A pre-existing recovery point is not ours to remove on an O_EXCL collision.
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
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


def _portable_restore_image(image, verified_digest):
    """Normalize only the private copy of an older WAL-marked, detached image."""
    with image.open('rb') as stream:
        header = stream.read(100)
    if header[18:20] == b'\x01\x01':
        return  # All new backups are already portable; no extra full-file pass.
    with closing(sqlite3.connect(image)) as db:
        _portable_journal(db)
    _archive_state(image)
    with image.open('rb') as stream:
        after = stream.read(100)
        # SQLite may update journal versions (18:20), change counter (24:28),
        # version-valid-for and writer version (92:100), but no other header or
        # data bytes. Hash with the original header to prove that exactly.
        if (len(after) != 100 or after[18:20] != b'\x01\x01'
                or (after[:18], after[20:24], after[28:92]) != (header[:18], header[20:24], header[28:92])
                or _stream_sha256(stream, header) != verified_digest):
            raise ValueError('旧版 WAL 备份的独立副本校验失败，未恢复')


def restore(home, selected):
    """Publish the verified private image, not a second read of the selected file."""
    home = Path(home)
    selected = _selected_backup(home, selected)
    ledger = home/'ledger.db'
    _require_regular(ledger, '台账文件')
    folder = _backup_folder(home)
    with tempfile.TemporaryDirectory(dir=home, prefix='.ledger-restore-') as temporary:
        image = Path(temporary)/'image.db'
        image.touch(mode=0o600, exist_ok=False)
        selected_state = _archive_state(selected)
        report = _require_verified(selected, image)
        _portable_restore_image(image, report.get('uncompressed_sha256') or report['sha256'])
        with image.open('r+b') as stream:
            os.fsync(stream.fileno())  # Surface write failures before touching the current ledger.
        if not _unchanged(selected, selected_state):
            raise ValueError('备份在恢复期间发生变化，未恢复')

        label = f'ledger-before-restore-{uuid4().hex}'
        if ledger.exists() and _ledger_is_corrupt(ledger):
            safety = _quarantine_corrupt(ledger, folder)
            label = safety.name
        elif ledger.exists():
            safety = backup(home, 'before-restore', protect=selected)
        else:
            safety = None
        moved = _move_sidecars(ledger, folder, label)
        try:
            if not _unchanged(selected, selected_state):
                raise ValueError('备份在恢复期间发生变化，未恢复')
            os.replace(image, ledger)
        except BaseException:
            _restore_sidecars(moved)
            raise
        return safety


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
    with tempfile.TemporaryDirectory(prefix='ocusage-restore-drill-') as temporary:
        image = Path(temporary)/'verified.db'
        selected_state = _archive_state(selected)
        report = _require_verified(selected, image)
        with closing(_open_image(image)) as original:
            source_digest = _logical_digest(original)
        image.unlink()
        workspace = Path(temporary)/'workspace'
        backup_folder = workspace/'backups'
        backup_folder.mkdir(parents=True)
        copied = backup_folder/selected.name
        if not _unchanged(selected, selected_state):
            raise ValueError('备份在恢复演练期间发生变化，未恢复')
        shutil.copyfile(selected, copied)
        source_sidecar = _sidecar(selected)
        if source_sidecar.exists() or source_sidecar.is_symlink():
            _require_regular(source_sidecar, '备份配置')
            shutil.copyfile(source_sidecar, _sidecar(copied))
        if _sha256(copied) != report['sha256'] or not _unchanged(selected, selected_state):
            raise ValueError('备份在恢复演练期间发生变化，未恢复')

        # A deliberately different current ledger proves the temporary restore
        # actually replaces data instead of merely opening the backup.
        fixture = dict(zip(core.FIELDS, (
            'restore-drill-fixture', 'restore-drill-session', 1000,
            'drill', 'drill-model', 999999, 1, 0, 0, 0, 0.0)))
        core.store([fixture], workspace/'ledger.db')
        safety = restore(workspace, copied)
        with closing(core.readonly(workspace/'ledger.db')) as restored:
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
