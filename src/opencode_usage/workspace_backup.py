"""Self-contained recovery points. Never restore over a running workspace."""
from datetime import datetime
from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
from uuid import uuid4

from . import core, safety, workspace, reporting


def checksum(path):
    with path.open('rb') as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda:stream.read(1024*1024), b''):
            digest.update(chunk)
        return digest.hexdigest()


def create(home):
    folder = safety._backup_folder(home)
    folder.mkdir(exist_ok=True)
    dest = folder/f"workspace-{datetime.now():%Y%m%d-%H%M%S}-{uuid4().hex[:8]}"
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        stage = Path(tmp)/'workspace'
        stage.mkdir(mode=0o700)
        safety._require_regular(home/'ledger.db','台账')
        counts = safety._snapshot(home/'ledger.db',stage/'ledger.db',None)
        # Include pending inputs and migration markers; skip derived reports and caches.
        for name in ('menu-config.json','workspace-owner.json','report-settings.json',
                     *workspace.PRICE_FILES, *workspace.STATE_FILES, *reporting.PRICE_MIGRATION_MARKERS,
                     '.state','prices','imports'):
            source = home/name
            if source.is_symlink():
                raise ValueError('完整备份不跟随链接：'+name)
            if not source.exists():
                continue
            targets = source.rglob('*') if source.is_dir() else (source,)
            for path in targets:
                if safety._redirects_path(path.lstat()):
                    raise ValueError('完整备份不跟随链接：'+path.name)
                if path.is_dir():
                    continue
                safety._require_regular(path,'工作文件')
                target = stage/path.relative_to(home)
                target.parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(path,target)
        active = workspace.active_price_path(home)
        if active.resolve()!=workspace.price_path(home,'model-prices.json').resolve():
            shutil.copyfile(active,stage/'external-prices.json')
        hashes = {p.relative_to(stage).as_posix():checksum(p) for p in stage.rglob('*') if p.is_file()}
        core.atomic_json(stage/'manifest.json',dict(version=1,counts=counts,files=hashes))
        verify(stage)
        stage.rename(dest)
    return dest


def verify(folder):
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError('备份目录无效')
    manifest = folder/'manifest.json'
    safety._require_regular(manifest,'清单')
    data = json.loads(manifest.read_text(encoding='utf-8'))
    if not isinstance(data,dict) or data.get('version')!=1:
        raise ValueError('目录备份清单无效')
    files = {}
    for path in folder.rglob('*'):
        if safety._redirects_path(path.lstat()):
            raise ValueError('备份中存在链接')
        if path != manifest and not path.is_dir():
            safety._require_regular(path,'备份')
            files[path.relative_to(folder).as_posix()] = checksum(path)
    if 'ledger.db' not in files or files != data.get('files') or not isinstance(data.get('counts'),dict):
        raise ValueError('工作目录备份校验失败')
    with closing(safety._open_image(folder/'ledger.db')) as db:
        if not safety._integrity_ok(db) or not safety._schema_ok(db) or safety._counts(db) != data['counts']:
            raise ValueError('备份台账结构、完整性或记录数量校验失败')
    return data['counts']


def manage(home, action, data):
    if action=='workspace-backup':
        path = create(home)
        return dict(message=f'已校验完整备份：{path}')
    folder = safety._backup_folder(home)
    archives = [p for p in folder.glob('workspace-*') if p.is_dir() and not p.is_symlink()]
    if action=='workspace-recover':
        path = next((p for p in archives if p.name==data.get('name')),None)
        if path is None or data.get('confirm') is not True:
            raise ValueError('请选择备份并确认。')
        counts = verify(path)
        target = home.parent/f'{home.name}-recovered-{uuid4().hex[:8]}'
        with tempfile.TemporaryDirectory(dir=home.parent) as temp:
            stage = Path(temp)/'restored'
            shutil.copytree(path,stage,symlinks=True)
            if verify(stage)!=counts:
                raise ValueError('恢复副本校验失败')
            (stage/'manifest.json').unlink()
            config = stage/'menu-config.json'
            if config.exists():
                value = json.loads(config.read_text(encoding='utf-8'))
                for key in ('price_sync_file','active_price_file','exchange','last_auto_export','refresh_minutes',
                            'sync_locks','export_dir','keep_latest_custom_export'):
                    value.pop(key,None)
                core.atomic_json(config,value)
            if (stage/'external-prices.json').exists():
                local = workspace.price_path(stage,'model-prices.json')
                if local.exists():
                    local.rename(stage/'before-external-prices.json')
                local.parent.mkdir(exist_ok=True)
                (stage/'external-prices.json').rename(local)
            reporting.report_settings(stage)
            stage.rename(target)
        return dict(message=f'已恢复为独立副本：{target}。当前工作目录未改变，副本已关闭自动交换。')
    rows = []
    for p in [*safety.backups(home), *archives]:
        try:
            complete = p in archives
            if complete:
                counts = verify(p)
                size = sum(f.stat().st_size for f in p.rglob('*') if f.is_file())
                status = '已校验'
            else:
                check = safety.verify_backup(p)
                counts,size = check.get('counts') or {},p.stat().st_size
                status = ('已校验' if check.get('checksum_ok') else '旧版结构完整') if check['ok'] else check['error']
            rows.append(dict(name=p.name, complete=complete, valid=complete or check['ok'],
                             count=counts.get('usage'), size=size, status=status,
                             at=datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec='seconds')))
        except (ValueError,OSError,KeyError,TypeError,sqlite3.Error) as exc:
            rows.append(dict(name=p.name,status=str(exc),valid=False))
    return sorted(rows,key=lambda row:row.get('at',''),reverse=True)
