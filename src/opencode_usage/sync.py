"""Content-addressed snapshot receipt state and local-device publication."""
import hashlib
import json
import os
from contextlib import closing
from pathlib import Path
from datetime import datetime, timezone

from . import core, files
from .workspace import state_path, inbox


def import_snapshot(source, ledger, device_name=None):
    """Compatibility helper; interactive imports use accept to save receipts."""
    return merge_snapshot(core.verified_snapshot(source), ledger, device_name)['added']


def _archive(source, home, data, *, digest=None):
    compressed = Path(source).suffix.lower() == '.gz'
    suffix = '.snapshot.json.gz' if compressed else '.snapshot.json'
    dest = inbox(home)/f'{core.content_hash(data) if digest is None else digest}{suffix}'
    core.atomic_json(dest, data, compress=compressed)
    return dest


def archive_snapshot(source, home):
    """Validate and retain a normalized copy without modifying its source."""
    return _archive(source, home, core.verified_snapshot(source))


def merge_snapshot(data, ledger, device_name=None, *, journal=False, share_locks=False):
    """Commit usage, provenance and metadata together; count actual changes."""
    rows = data['records']
    sources = data.get('sources', {})
    if data['version'] == 1:
        sources = {r['message_id']: [{'id': data['device'], 'name': device_name or data['device']}] for r in rows}
    result = dict(added=0, updated=0, same=0, metadata_updated=0)
    with closing(core.connect(ledger)) as c, c:
        core.metadata_schema(c)
        existing = dict(core.existing_usage(c, (r['message_id'] for r in rows)))
        for row in rows:
            old = existing.get(row['message_id'])
            key = core.compare(row, old)
            if key == 'conflicts':
                raise ValueError(f"消息存在不兼容变化，未写入: {row['message_id']}")
            result[key] += 1
        core.store(rows, ledger, sources, connection=c, existing=existing)
        changed_sessions = set()
        for s in data.get('sessions', []):
            sid = s['session_id']
            if core.merge_metadata(c, sid, s.get('title'), s.get('project'), s.get('time_updated')):
                changed_sessions.add(sid)
        result['metadata_updated'] = len(changed_sessions)
        if journal:
            from .pricing import history, exchange
            added, conflicts = exchange.receive(c, data) if share_locks and data.get('price_locks') else (0,0)
            history.record(c,'import','导入 · '+data['device'],len(rows),
                           dict(result,locks=added,kept_local_locks=conflicts))
    return result


def accept(home, source, data, ledger, device_name=None, *, digest=None):
    """Shared manual/automatic import: retain retry input until receipt is saved."""
    if 'content_hash' in data or digest is not None:
        _incoming_hash(source, data, digest)
    archived = _archive(source, home, data, digest=digest)
    from .interaction import configuration
    result = merge_snapshot(data, ledger, device_name, journal=True,
                            share_locks=configuration(home).get('sync_locks') is True)
    receive(home, data, source, digest=digest)
    consume(home, archived)
    consume(home, source)
    return result


def load(home):
    path = state_path(home, 'sync-state.json')
    if not path.exists():
        return {'devices': {}}
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict) or not isinstance(data.get('devices'), dict):
        raise ValueError(f'同步状态格式无效：{path}')
    if any(not isinstance(value, dict) or not isinstance(value.get('recent_hashes', []), list)
           for value in data['devices'].values()):
        raise ValueError(f'同步设备状态格式无效：{path}')
    return data


def receive(home, data, source, check_only=False, *, digest=None):
    state = load(home)
    digest = core.content_hash(data) if digest is None else digest
    device = data.get('device')
    if not isinstance(device, str) or not device.strip():
        raise ValueError('快照设备 ID 无效')
    previous = state['devices'].get(device, {})
    if check_only:
        return digest in previous.get('recent_hashes', [])
    hashes = previous.get('recent_hashes', [])
    hashes = [h for h in hashes if h != digest] + [digest]
    entry = dict(name=data.get('device_name') or device,
        exported_at=data.get('exported_at'), received_at=datetime.now(timezone.utc).isoformat(),
        content_hash=digest, records=len(data['records']), recent_hashes=hashes[-20:])
    if str(previous.get('exported_at') or '') > str(entry.get('exported_at') or ''):
        entry = dict(previous, recent_hashes=hashes[-20:])
    if data.get('price_locks'):
        from .interaction import configuration
        if configuration(home).get('sync_locks') is True:
            entry['locks_received'] = digest
    state['devices'][device] = entry
    core.atomic_json(state_path(home, 'sync-state.json'), state)


def _incoming_hash(path, data, digest=None):
    """Check the declaration, when present, while hashing for selection or receipt lookup."""
    digest = core.content_hash(data) if digest is None else digest
    if 'content_hash' in data and data['content_hash'] != digest:
        raise ValueError(f'快照内容哈希无效：{Path(path).name}')
    return digest


def skip_received(home, data, source, *, digest=None):
    """A newer export can replay an acknowledged payload (including a format switch)."""
    previous = load(home)['devices'].get(data['device'], {})
    digest = _incoming_hash(source, data, digest)
    if digest not in previous.get('recent_hashes', []):
        return False
    if data.get('price_locks') and previous.get('locks_received') != digest:
        from .interaction import configuration
        if configuration(home).get('sync_locks') is True:
            return False
    if str(data.get('exported_at') or '') > str(previous.get('exported_at') or ''):
        receive(home, data, source, digest=digest)  # Advance the receipt without merging twice.
    consume(home, source)
    return True


def consume(home, path):
    """Delete only an acknowledged local inbox item, never an external source."""
    path = Path(path)
    folders = (inbox(home), Path(home)/'imports')
    if not path.is_symlink() and any(not folder.is_symlink() and path.parent.resolve() == folder.resolve() for folder in folders):
        path.unlink(missing_ok=True)


def publication_names(device):
    plain = f'{device}.snapshot.json'
    return plain, plain + '.gz'


def _heartbeat(folder, device):
    path = folder/f'{device}.status.json'
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f'设备心跳不是普通文件：{path.name}')
    if not path.exists():
        return {}
    beat = json.loads(path.read_text(encoding='utf-8'))
    if (not isinstance(beat, dict) or beat.get('format') != 'ocusage-status' or
            beat.get('version') != 1 or beat.get('device') != device):
        raise ValueError(f'设备心跳格式无效：{path.name}')
    return beat


def current_exchange_snapshot(path, data, *, digest=None):
    """Resolve competing slots; skip_received checks any selected input before merge."""
    device = data['device']
    names = publication_names(device)
    if path.name not in names:
        return True  # Manually named source; there is no automatic slot to resolve.
    alternate = path.with_name(names[1] if path.name == names[0] else names[0])
    if not alternate.exists() and not alternate.is_symlink():
        return True  # A single snapshot never depends on heartbeat delivery.
    try:
        advertised = _heartbeat(path.parent, device).get('content_hash')
    except (ValueError, OSError):
        advertised = None
    digest = _incoming_hash(path, data, digest)
    if digest == advertised:
        return True
    if alternate.is_symlink() or not alternate.is_file():
        raise ValueError('交换快照存在未确认的同名副本')
    other = core.read_snapshot(alternate)
    if other['device'] != device:
        return True
    other_digest = _incoming_hash(alternate, other)
    if digest == other_digest:
        return True  # Regular receipt processing will deduplicate the second copy.
    if advertised == other_digest:
        return False
    raise ValueError('两种交换快照内容不同，等待发布心跳确认')


def read_publication(path, device, repair_receipt=None):
    """Return only verified receipt fields, or None if this slot needs a rewrite."""
    if path.is_symlink() or not path.is_file():
        raise ValueError(f'自动发布目标不是普通文件：{path.name}')
    data = core.read_snapshot(path)
    if (data['version'] != 2 or data['device'] != device or not isinstance(data.get('exported_at'), str) or
            not isinstance(data.get('content_hash'), str)):
        raise ValueError(f'不是本机的自动发布快照，保留原文件：{path.name}')
    digest = core.content_hash(data)
    if digest != data['content_hash']:
        # A sole, previously published slot can be repaired, never reused on its header alone.
        if (repair_receipt and _published_here(path, device, repair_receipt) and
                repair_receipt.get('exported_at') == data['exported_at'] and
                repair_receipt.get('content_hash') == data['content_hash']):
            return None
        raise ValueError(f'快照内容哈希无效：{path.name}')
    if not core.valid_export_time(data['exported_at']):
        return None
    return dict(exported_at=data['exported_at'], content_hash=digest, records=len(data['records']))


def _publication_key(path):
    # Bind the local receipt to the exact destination without leaking its path into reports.
    return hashlib.sha256(os.fsencode(path)).hexdigest()


def _published_here(path, device, previous):
    if previous.get('device') != device:
        return False
    if 'target_key' in previous:
        return previous['target_key'] == _publication_key(path)
    # 0.2.6 always wrote plain JSON and didn't record a destination key.
    return path.name == publication_names(device)[0]


def _retire_previous(path, device, previous, beat):
    """Only retire a file matching our prior publication receipt, never an import or v1 source."""
    if not _published_here(path, device, previous):
        return
    if beat and (beat.get('content_hash') != previous.get('content_hash') or
                 beat.get('checked_at') != previous.get('checked_at')):
        return
    try:
        before = path.lstat()
        if before.st_nlink != 1:
            return
        data = read_publication(path, device)
        if (data is None or data['exported_at'] != previous.get('exported_at') or
                data['content_hash'] != previous.get('content_hash')):
            return
        after = path.lstat()
    except (ValueError, OSError):
        return  # Missing, invalid, unreadable, or legacy: leave it alone.
    if os.path.samestat(before, after) and before.st_ctime_ns == after.st_ctime_ns and before.st_mtime_ns == after.st_mtime_ns:
        path.unlink()


def _publish_snapshot(ledger, device, config, destination, repair_receipt):
    before = files.file_stamp(destination)
    current = read_publication(destination, device, repair_receipt) if before is not None else None
    data = core.export_data(ledger, device, config['device_name'], include_metadata=config.get('sync_metadata', False),
                            local_only=not config.get('relay_history', False))
    if config.get('sync_locks') is True:
        from .pricing.exchange import attach
        attach(ledger,data)
    digest = data['content_hash']
    # The exchange client may replace the file while we read it or build the export.
    if files.file_stamp(destination) != before:
        raise ValueError(f'自动发布目标已发生变化，请重试：{destination.name}')
    if current is not None and current['content_hash'] == digest:
        return current, before

    core.atomic_json(destination, data, compress=destination.suffix == '.gz')
    del data  # Don't hold the ledger export while parsing its on-disk replacement.
    before = files.file_stamp(destination)
    for attempt in range(2):
        current = read_publication(destination, device)
        after = files.file_stamp(destination)
        if current is None:
            reason = '导出时间无效'
        elif current['content_hash'] != digest:
            reason = '回读内容与本次导出不一致'
        elif after == before and before is not None:
            return current, after
        elif before is None or after is None or before[:4] != after[:4]:
            reason = '回读期间目标消失、被替换或文件属性已改变'
        elif attempt == 0:
            # Same device, inode, mode and size. A sync client may have touched
            # ctime/mtime: require a second complete, stable read, never rewrite.
            before = after
            continue
        else:
            reason = '两次回读期间文件时间戳均发生变化'
        raise ValueError(f'新发布快照验证失败（{reason}）：{destination.name}；请等待交换目录同步完成后重试')


def publish(home, ledger, device, config):
    """Publish the verified local snapshot and heartbeat; return its on-disk format and byte count."""
    exchange = validate_exchange(home, config['exchange'])
    names = publication_names(device)
    if Path(names[0]).name != names[0] or '\\' in device:
        raise ValueError('设备 ID 不能包含路径')
    compressed = config.get('compress_snapshots', False)
    if type(compressed) is not bool:
        raise ValueError('compress_snapshots 必须是布尔值')
    exchange.mkdir(parents=True, exist_ok=True)
    destination, alternate = (exchange/name for name in (reversed(names) if compressed else names))
    state = load(home)
    previous = state.get('published', {})
    if not isinstance(previous, dict):
        raise ValueError('本机发布状态格式无效')
    beat = _heartbeat(exchange, device)
    switching = alternate.exists()
    receipt, verified_stamp = _publish_snapshot(ledger, device, config, destination, None if switching else previous)
    result = files.snapshot_file_info(destination, verified_stamp)
    state['published'] = dict(device=device, checked_at=datetime.now(timezone.utc).isoformat(),
        transport='unknown', target_key=_publication_key(destination), **receipt, **result)
    last = state_path(home, 'collection-status.json')
    collection = json.loads(last.read_text(encoding='utf-8')) if last.exists() else {}
    if switching:
        # A failed unlink leaves the old receipt and heartbeat intact for retry.
        _retire_previous(alternate, device, previous, beat)
    core.atomic_json(exchange/f'{device}.status.json', dict(format='ocusage-status', version=1,
        device=device, name=config['device_name'], checked_at=state['published']['checked_at'],
        last_success=collection.get('last_success'), collection_ok=collection.get('ok'),
        content_hash=receipt['content_hash']))
    core.atomic_json(state_path(home, 'sync-state.json'), state)
    return result


def validate_exchange(home, exchange):
    home, exchange = Path(home).resolve(), Path(exchange).resolve()
    if home == exchange or home in exchange.parents or exchange in home.parents:
        raise ValueError('交换目录必须与本机工作目录分开，不能互相包含')
    return exchange


def configure_exchange(home, config, value):
    from .paths import export_directory, local_path
    if not value:
        config.pop('exchange', None)
        return
    folder = validate_exchange(home, local_path(value))
    export_directory(home, dict(config, exchange=folder))
    folder.mkdir(parents=True, exist_ok=True)
    config['exchange'] = str(folder)


def read_heartbeats(home, exchange):
    state_file = state_path(home, 'sync-state.json')
    existed = state_file.exists()
    state = load(home)
    changed = False
    for path in Path(exchange).glob('*.status.json'):
        try:
            if path.is_symlink() or not path.is_file():
                continue
            data = json.loads(path.read_text(encoding='utf-8'))
            entry = state['devices'].get(data.get('device'))
            if data.get('format') != 'ocusage-status' or not entry:
                continue
            updates = {'collection_ok': data.get('collection_ok')}
            for key in ('checked_at', 'last_success'):
                value = data.get(key)
                if value:
                    datetime.fromisoformat(value)
                    updates[key] = value
            # Never let a heartbeat acknowledge a different usage snapshot.
            if entry.get('content_hash') == data.get('content_hash'):
                if any(key not in entry or entry[key] != value for key, value in updates.items()):
                    entry.update(updates)
                    changed = True
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    if changed or not existed:
        core.atomic_json(state_file, state)


def status(home):
    data = load(home)
    now = datetime.now(timezone.utc)
    for device in data['devices'].values():
        try:
            age = (now - datetime.fromisoformat(device.get('checked_at') or device['exported_at'])).total_seconds()
            device['stale'] = age > 86400
        except (ValueError, TypeError, KeyError):
            device['stale'] = None
    return data
