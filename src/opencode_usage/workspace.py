"""Select and migrate a single-device workspace; preserve the source as backup."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
from .paths import local_path


STATE_FILES = ('collection-status.json', 'last-sync.json', 'report-status.json',
               'sync-state.json', 'update-check.json', 'pending-update.json',
               'sync.log', 'sync.previous.log', 'diagnostics.json', 'refresh-backup.json',
               'render-cache.json', 'scheduled.json', 'expenses.json', 'view.json')

PRICE_FILES = ('model-prices.json', 'reverix-prices.json')

LEDGER_ARTIFACTS = {'ledger.db', 'ledger.db-wal', 'ledger.db-shm', 'ledger.db-journal', '.ocusage.lock'}


def _sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.digest()


def _files_equal(first, second):
    with Path(first).open('rb') as left, Path(second).open('rb') as right:
        while True:
            a, b = left.read(1024 * 1024), right.read(1024 * 1024)
            if a != b:
                return False
            if not a:
                return True


def archive_identical_legacy(home, source, target):
    """Archive a known duplicate, never overwrite or delete either copy."""
    from uuid import uuid4
    home, source, target = Path(home), Path(source), Path(target)
    if source.is_symlink() or target.is_symlink() or not source.is_file() or not target.is_file():
        raise ValueError(f'旧文件迁移冲突，未修改：{source.name}')
    if not _files_equal(source, target):
        raise ValueError(f'旧文件内容冲突，保留两份：{source.name}')
    folder = home/'backups'/'legacy-files'
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()) or (home/'backups').is_symlink():
        raise ValueError('旧文件备份目录不可用，未修改')
    folder.mkdir(parents=True, exist_ok=True)
    destination = folder/f'{source.name}.{uuid4().hex}.bak'
    source.rename(destination)


def price_path(home, name):
    """Read legacy prices until a locked startup migrates them."""
    if name not in PRICE_FILES:
        raise ValueError(f'未知价格文件：{name}')
    home = Path(home)
    folder = home/'prices'
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        raise ValueError('价格目录 prices 不可用')
    legacy, target = home/name, folder/name
    if legacy.is_symlink() or target.is_symlink():
        raise ValueError(f'价格文件不能是符号链接：{name}')
    if legacy.exists() and target.exists():
        raise ValueError(f'价格文件位置冲突，请保留两份并检查：{name}')
    return legacy if legacy.exists() else target


def active_price_path(home):
    """Resolve the configured single price file without a silent local fallback."""
    home = Path(home)
    config = home/'menu-config.json'
    if config.exists():
        data = json.loads(config.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            raise ValueError('菜单配置格式无效')
        value = data.get('active_price_file')
        if value:
            if not isinstance(value, str):
                raise ValueError('价格文件路径无效')
            path = local_path(value)
            if path.is_symlink() or not path.is_file():
                raise ValueError(f'价格文件不可用：{path}；未切换到本地副本')
            return path
    return price_path(home, 'model-prices.json')


def organize_prices(home):
    """Move known legacy price files only after checking every destination."""
    home = Path(home)
    duplicates = []
    for name in PRICE_FILES:
        source, target = home/name, home/'prices'/name
        if source.exists() and target.exists():
            if source.is_symlink() or target.is_symlink() or not source.is_file() or not target.is_file() or not _files_equal(source, target):
                raise ValueError(f'价格文件位置冲突，请保留两份并检查：{name}')
            duplicates.append((source, target))
        else:
            price_path(home, name)
    for source, target in duplicates:
        archive_identical_legacy(home, source, target)
    paths = [(home/name, price_path(home, name)) for name in PRICE_FILES]
    pending = [source for source, resolved in paths if resolved == source and source.exists()]
    if any(not source.is_file() for source in pending):
        raise ValueError('旧价格文件不可用，未移动')
    if pending:
        folder = home/'prices'
        folder.mkdir(exist_ok=True)
        for source in pending:
            source.rename(folder/source.name)


def state_path(home, name):
    """Read legacy locations until the next locked startup migrates them."""
    if name not in STATE_FILES:
        raise ValueError(f'未知内部状态文件：{name}')
    home = Path(home)
    folder = home/'.state'
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        raise ValueError('内部状态目录 .state 不可用')
    legacy = home/name
    target = folder/name
    if legacy.is_symlink() or target.is_symlink():
        raise ValueError(f'内部状态文件不能是符号链接：{name}')
    if legacy.exists() and target.exists():
        raise ValueError(f'状态文件位置冲突，请保留两份并检查：{name}')
    return legacy if legacy.exists() else target


def organize_state(home):
    """Move only known internal files while the caller holds the workspace lock."""
    home = Path(home)
    folder = home/'.state'
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        raise ValueError('内部状态目录 .state 不可用；未移动文件')
    pending = [home/name for name in STATE_FILES if (home/name).exists() or (home/name).is_symlink()]
    duplicates = []
    for source in pending:
        target = folder/source.name
        if source.is_symlink() or not source.is_file() or target.is_symlink():
            raise ValueError(f'状态文件迁移冲突，未覆盖：{source.name}')
        if target.exists():
            if not target.is_file() or not _files_equal(source, target):
                raise ValueError(f'状态文件迁移冲突，未覆盖：{source.name}')
            duplicates.append(source)
    for source in duplicates:
        archive_identical_legacy(home, source, folder/source.name)
    pending = [source for source in pending if source not in duplicates]
    if pending:
        folder.mkdir(exist_ok=True)
        for source in pending:
            source.rename(folder/source.name)
    organize_inbox(home)
    organize_prices(home)


def inbox(home):
    """Private retry queue, created only when needed."""
    folder = Path(home)/'.state'
    target = folder/'inbox'
    if folder.is_symlink() or target.is_symlink() or (target.exists() and not target.is_dir()):
        raise ValueError('导入队列目录不可用')
    return target


def snapshot_files(folder):
    """Enumerate only the two supported on-disk snapshot names, not temporary files."""
    return [path for pattern in ('*.snapshot.json', '*.snapshot.json.gz')
            for path in Path(folder).glob(pattern)]


def organize_inbox(home):
    legacy = Path(home)/'imports'
    target = inbox(home)
    if not legacy.exists() and not legacy.is_symlink():
        return
    if legacy.is_symlink() or not legacy.is_dir():
        raise ValueError('旧导入目录不可用，未迁移')
    paths = snapshot_files(legacy)
    for path in paths:
        if path.is_symlink() or not path.is_file() or (target/path.name).exists() or (target/path.name).is_symlink():
            raise ValueError(f'导入队列迁移冲突，未覆盖：{path.name}')
    if paths:
        target.mkdir(parents=True, exist_ok=True)
        for path in paths:
            path.rename(target/path.name)
    if not any(legacy.iterdir()):
        try:
            legacy.rmdir()
        except OSError:
            from .terminal import notice
            notice('旧 imports 已为空，但系统暂不允许删除；已保留，不影响使用。', 'warn')


def pointer():
    return Path.home() / ".config/ocusage/workspace.json"


def current():
    p = pointer()
    if p.exists():
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get('workspace'), str) or not data['workspace'].strip():
            raise ValueError(f'工作目录指针格式无效：{p}')
        path = local_path(data['workspace'])
        if not path.is_absolute() or not path.is_dir():
            raise ValueError(f"工作目录不可用，请检查云盘挂载或 {p}")
        return path
    return Path.home() / ".local/share/ocusage"


def _workspace_ancestor(path, source):
    # Alternate mount or case spellings can survive resolve(); compare directory identities.
    return next((p for p in path.parents if p.is_dir() and p.samefile(source)), None)


def _copied_price_path(value, source, stage, destination):
    path = local_path(value)
    if path.is_symlink():  # Price readers refuse a final symlink; don't turn it into a usable file.
        return None
    resolved = path.resolve()
    root = _workspace_ancestor(resolved, source)
    if root is None:
        return None
    relative = Path()
    for name in resolved.relative_to(root).parts:
        original = source / relative / name
        if not (stage / relative / name).exists() and original.exists():
            # The source volume may accept a spelling the destination doesn't.
            matches = [p.name for p in original.parent.iterdir() if p.samefile(original)]
            if len(matches) != 1:
                raise ValueError(f'无法确认已复制的价格路径：{original}')
            name, = matches
        relative /= name
    if path.is_file() != (stage / relative).is_file():
        raise ValueError(f'无法确认已复制的价格路径：{path}')
    return destination / relative


def _rebase_price_paths(stage, source, destination):
    config = stage / 'menu-config.json'
    if config.is_symlink():
        raise ValueError(f'工作目录含符号链接，停止迁移：{config}')
    if not config.exists():
        if (source / config.name).exists():
            raise ValueError(f'目标不能按 {config.name} 读取原菜单配置，请核对文件名大小写。')
        return
    data = json.loads(config.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise ValueError('菜单配置格式无效')
    changed = False
    for key in ('active_price_file', 'price_sync_file'):
        value = data.get(key)
        if value is None or value == '':
            continue
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f'配置路径无效：{key}')
        copied = _copied_price_path(value, source, stage, destination)
        if copied is not None:
            data[key] = str(copied)
            changed = True
    if changed:
        from .core import atomic_json
        atomic_json(config, data)


def migrate(source, destination):
    source, destination = Path(source).resolve(), Path(destination).expanduser().resolve()
    if not source.is_dir() or source == destination or _workspace_ancestor(destination, source) is not None or destination in source.parents:
        raise ValueError("目标必须是源目录之外的新目录")
    if destination.exists():
        raise ValueError("目标目录已存在，请选择一个尚不存在的目录，避免覆盖数据")
    destination.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".ocu-migrate-", dir=destination.parent))
    try:
        # Do not copy root SQLite live sidecars or traverse user symlinks.
        for p in source.rglob("*"):
            if p.is_symlink():
                raise ValueError(f"工作目录含符号链接，停止迁移：{p}")

        def ignore_root_artifacts(directory, names):
            if Path(directory) == source:
                return set(names) & LEDGER_ARTIFACTS
            return set()

        shutil.copytree(source, stage, dirs_exist_ok=True, ignore=ignore_root_artifacts)
        for p in source.rglob("*"):
            if p.is_file() and not (p.parent == source and p.name in LEDGER_ARTIFACTS):
                copied = stage / p.relative_to(source)
                if _sha256(p) != _sha256(copied):
                    raise ValueError(f"文件校验失败：{p}")
        ledger = source / "ledger.db"
        if ledger.exists():
            from . import core
            if ledger.is_symlink() or not ledger.is_file():
                raise ValueError('迁移台账不是普通文件')
            with closing(core.readonly(ledger)) as src, closing(sqlite3.connect(stage / "ledger.db")) as dst:
                src.backup(dst)
                if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("迁移台账完整性检查失败")
        _rebase_price_paths(stage, source, destination)
        stage.rename(destination)
        config = pointer()
        temp = None
        try:
            config.parent.mkdir(parents=True, exist_ok=True)
            fd, temp = tempfile.mkstemp(prefix=".workspace-", dir=config.parent)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"workspace": str(destination)}, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp, config)
        except (OSError, ValueError, TypeError):
            # A failed pointer switch must not leave a destination that blocks retry.
            try:
                destination.rename(stage)
            except OSError:
                pass
            raise
        finally:
            if temp is not None and os.path.exists(temp):
                os.unlink(temp)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    return destination
