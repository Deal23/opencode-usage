"""Best-effort version checks and explicit HTTPS updates; never upload usage."""
import hashlib
import re
import stat
import subprocess
import sys
import json
import tempfile
import time
import zipfile
import zlib
import os
import shutil
from contextlib import ExitStack
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from urllib.request import Request, urlopen

from . import __version__
from .terminal import notice
from .workspace import state_path

GITHUB_REPOSITORY = "Deal23/opencode-usage"
GITHUB_API_URL = f"https://api.github.com/repos/{GITHUB_REPOSITORY}"
COMMIT_URL = f"{GITHUB_API_URL}/commits/main"
VERSION_URL = f"https://raw.githubusercontent.com/{GITHUB_REPOSITORY}/{{commit}}/pyproject.toml"
API_VERSION_URL = f"{GITHUB_API_URL}/contents/pyproject.toml?ref={{commit}}"
TREE_URL = f"{GITHUB_API_URL}/git/trees/{{tree}}?recursive=1"
ARCHIVE_URLS = (
    f"https://codeload.github.com/{GITHUB_REPOSITORY}/zip/{{commit}}",
    f"https://github.com/{GITHUB_REPOSITORY}/archive/{{commit}}.zip",
)
MAX_ARCHIVE_BYTES = 20 * 1024 * 1024
MAX_SOURCE_BYTES = 100 * 1024 * 1024
MAX_JSON_BYTES = 4 * 1024 * 1024
MAX_TREE_ENTRIES = 20000
UP_TO_DATE = '已是最新版本'
AHEAD = '本机版本高于远端'
CHECK_FAILED = '暂无法检查更新 · 本地统计不受影响'
NO_UPGRADE = (UP_TO_DATE, AHEAD, CHECK_FAILED)


@dataclass(frozen=True)
class UpdateResolution:
    """Immutable GitHub commit and tree identifiers resolved for one update."""

    commit: str
    tree: str


def clean_workspace(home, mode):
    """Remove or archive workspace contents other than persistent data."""
    from uuid import uuid4
    from .paths import local_path
    from .reporting import PRICE_MIGRATION_MARKERS
    from .safety import _backup_folder, _redirects_path, _sqlite_sidecars
    from .workspace import LEDGER_ARTIFACTS, PRICE_FILES, price_path
    if mode not in ('overwrite', 'archive'):
        raise ValueError('请选择覆盖或归档')
    home = Path(home).absolute()
    state = home / '.state'
    protected = set()

    def protect(path, missing_ok=False):
        try:
            info = path.lstat()
        except FileNotFoundError as exc:
            if missing_ok:
                return None
            raise ValueError(f'保留路径不存在，未清理工作目录：{path}') from exc
        if _redirects_path(info) or not info.st_ino:
            raise ValueError(f'无法确认保留路径，未清理工作目录：{path}')
        protected.add((info.st_dev, info.st_ino))  # Use the filesystem's identity, not spelling or casefold.
        return info

    protect(home)
    candidates = [(p, p.lstat()) for p in home.iterdir()]
    state_info = protect(state, missing_ok=True)
    if state_info:
        if not stat.S_ISDIR(state_info.st_mode):
            raise ValueError('内部状态目录不可用，未清理工作目录')
        candidates.extend((p, p.lstat()) for p in state.iterdir())
    for name in (*LEDGER_ARTIFACTS, *PRICE_FILES, *PRICE_MIGRATION_MARKERS, 'prices', 'backups',
                 'workspace-owner.json', 'report-settings.json'):
        protect(home / name, missing_ok=True)
    for name in (*PRICE_MIGRATION_MARKERS, 'pending-update.json', 'inbox'):
        protect(state / name, missing_ok=True)

    # Read one configuration snapshot; a malformed explicit path must not become a default.
    config_path = home / 'menu-config.json'
    info = protect(config_path, missing_ok=True)
    if info and not stat.S_ISREG(info.st_mode):
        raise ValueError('菜单配置必须是普通文件')
    config = json.loads(config_path.read_text(encoding='utf-8')) if info else {}
    if not isinstance(config, dict):
        raise ValueError('菜单配置格式无效')
    if not config.get('active_price_file'):
        price_path(home, 'model-prices.json')  # Keep the existing legacy/current location conflict check.
    for key in ('db', 'active_price_file', 'price_sync_file'):
        value = config.get(key)
        if value is None or value == '':
            continue
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f'配置路径无效：{key}')
        path = local_path(value).absolute()
        # Keep the whole entry containing the file, at either cleanup depth.
        for parent in reversed(path.parents):
            if parent not in home.parents:
                protect(parent)
        if not stat.S_ISREG(protect(path).st_mode):
            raise ValueError(f'配置的文件不可用：{path}')
        if key == 'db':
            for sidecar in _sqlite_sidecars(path):
                protect(sidecar, missing_ok=True)

    entries = []
    for path, info in candidates:
        if (info.st_dev, info.st_ino) not in protected:
            # A live source can replace a WAL between the two identity lookups.
            if not info.st_ino or not os.path.samestat(info, path.lstat()):
                raise ValueError(f'路径已变更或无法确认，未清理工作目录：{path}')
            entries.append(path)
    if not entries:
        return None
    destination = None
    if mode == 'archive':
        destination = _backup_folder(home) / ('update-archive-' + uuid4().hex)
        destination.mkdir(parents=True)
    for path in entries:
        if destination:
            target = destination / path.relative_to(home)
            target.parent.mkdir(parents=True, exist_ok=True)
            path.rename(target)
        elif path.is_symlink() or not path.is_dir():
            path.unlink()
        else:
            shutil.rmtree(path)
    return destination


def version_tuple(version):
    if not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("无法识别版本格式")
    return tuple(map(int, version.split(".")))


def _validate_sha(value, label):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}", value):
        raise ValueError(f"{label}格式无效")
    return value


def _declared_length(response, limit, label):
    headers = getattr(response, "headers", None)
    raw_length = headers.get("Content-Length") if headers is not None else None
    if raw_length is None:
        return None
    if not isinstance(raw_length, str) or not re.fullmatch(r"\d+", raw_length):
        raise ValueError(f"{label}长度响应无效")
    declared = int(raw_length)
    if declared > limit:
        raise ValueError(f"{label}过大")
    return declared


def _read_limited(response, limit, declared=None):
    chunks = []
    total = 0
    while True:
        chunk = response.read(min(65536, limit - total + 1))
        if not chunk:
            if declared is not None and total != declared:
                raise ValueError("GitHub 响应下载不完整")
            return b"".join(chunks)
        if not isinstance(chunk, (bytes, bytearray)):
            raise ValueError("GitHub 响应格式无效")
        total += len(chunk)
        if total > limit or (declared is not None and total > declared):
            raise ValueError("GitHub 响应过大或长度无效")
        chunks.append(bytes(chunk))


def _fetch_json(url, limit=MAX_JSON_BYTES, timeout=5):
    request = Request(url, headers={"User-Agent": "OCU-updater", "Accept": "application/vnd.github+json"})
    with urlopen(request, timeout=timeout) as response:
        declared = _declared_length(response, limit, "GitHub 响应")
        data = _read_limited(response, limit, declared)
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("GitHub 响应格式无效") from exc


def resolve_update(timeout=5):
    """Resolve mutable main once; every later request uses these immutable IDs."""
    payload = _fetch_json(COMMIT_URL, timeout=timeout)
    if not isinstance(payload, dict):
        raise ValueError("GitHub 提交响应格式无效")
    commit = _validate_sha(payload.get("sha"), "GitHub 提交")
    commit_data = payload.get("commit")
    tree = commit_data.get("tree") if isinstance(commit_data, dict) else None
    if not isinstance(tree, dict):
        raise ValueError("GitHub 提交缺少文件树")
    return UpdateResolution(commit, _validate_sha(tree.get("sha"), "GitHub 文件树"))


def _validate_relative_path(path, directory=False):
    if not isinstance(path, str) or not path or "\x00" in path or "\\" in path:
        raise ValueError("安装包路径不安全")
    if path.startswith("/") or re.match(r"^[A-Za-z]:", path):
        raise ValueError("安装包路径不安全")
    if any(ord(char) < 32 or ord(char) == 127 for char in path):
        raise ValueError("安装包路径不安全")
    parts = path.split("/")
    if directory and parts and parts[-1] == "":
        parts = parts[:-1]
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise ValueError("安装包路径不安全")
    reserved = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                *(f"LPT{i}" for i in range(1, 10))}
    for part in parts:
        if ":" in part or part.endswith((" ", ".")) or part.split(".", 1)[0].upper() in reserved:
            raise ValueError("安装包路径不安全")
    return parts


def fetch_update_tree(resolution, timeout=5):
    """Load and strictly validate the complete Git tree for a resolved commit."""
    _validate_sha(resolution.commit, "GitHub 提交")
    tree_sha = _validate_sha(resolution.tree, "GitHub 文件树")
    payload = _fetch_json(TREE_URL.format(tree=tree_sha), timeout=timeout)
    if not isinstance(payload, dict) or payload.get("sha") != tree_sha:
        raise ValueError("GitHub 文件树与提交不匹配")
    if payload.get("truncated") is not False:
        raise ValueError("GitHub 文件树不完整")
    entries = payload.get("tree")
    if not isinstance(entries, list) or not entries or len(entries) > MAX_TREE_ENTRIES:
        raise ValueError("GitHub 文件树格式无效")
    blobs = {}
    seen = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("GitHub 文件树条目格式无效")
        path = entry.get("path")
        parts = _validate_relative_path(path)
        path = "/".join(parts)
        if path in seen:
            raise ValueError("GitHub 文件树包含重复路径")
        seen.add(path)
        kind = entry.get("type")
        mode = entry.get("mode")
        sha = _validate_sha(entry.get("sha"), "GitHub 文件树条目")
        if kind == "blob":
            if mode not in ("100644", "100755"):
                raise ValueError("GitHub 文件树包含不受支持的符号链接")
            blobs[path] = sha
        elif kind == "tree":
            if mode not in ("040000", "40000"):
                raise ValueError("GitHub 文件树目录格式无效")
        else:
            raise ValueError("GitHub 文件树包含不受支持的对象")
    for path in blobs:
        parts = path.split("/")
        for index in range(1, len(parts)):
            if "/".join(parts[:index]) in blobs:
                raise ValueError("GitHub 文件树路径冲突")
    return blobs


def check(force=False):
    """Only fetch public package metadata; no tokens, titles or paths transmitted."""
    from .core import DEFAULT_LEDGER, atomic_json
    cache = state_path(DEFAULT_LEDGER.parent, 'update-check.json')
    if not force:
        try:
            saved = json.loads(cache.read_text(encoding='utf-8'))
            if not isinstance(saved, dict):
                raise ValueError('更新缓存格式无效')
            ttl = 300 if saved.get('message') == CHECK_FAILED else 21600
            if saved.get('format') == 2 and saved.get("installed") == __version__ and 0 <= time.time() - saved["at"] < ttl:
                return saved['message']
        except (OSError, ValueError, KeyError, TypeError):
            pass
    def remember(message):
        try:
            atomic_json(cache, dict(format=2, at=time.time(), installed=__version__, message=message))
        except OSError:
            pass
        return message
    try:
        resolution = resolve_update(timeout=2)
    except (OSError, ValueError, HTTPException):
        return remember(CHECK_FAILED)
    for template in (VERSION_URL, API_VERSION_URL):
        try:
            url = template.format(commit=resolution.commit)
            request = Request(url, headers={"User-Agent": "OCU-version-check", "Accept": "application/vnd.github.raw+json"})
            with urlopen(request, timeout=2) as response:
                declared = _declared_length(response, 128 * 1024, "版本响应")
                text = _read_limited(response, 128 * 1024, declared).decode("utf-8")
            match = re.search(r'^version\s*=\s*"(\d+\.\d+\.\d+)"', text, re.M)
            if not match:
                raise ValueError("无法识别远端版本")
            latest = match[1]
            if version_tuple(latest) > version_tuple(__version__):
                return remember(f"发现新版本 {latest} · 设置 → 更新程序")
            return remember(UP_TO_DATE if version_tuple(latest) == version_tuple(__version__) else AHEAD)
        except (OSError, ValueError, HTTPException):
            continue
    return remember(CHECK_FAILED)


def _archive_layout(archive, expected_root=None):
    """Validate ZIP paths and types before reading or extracting any member."""
    with zipfile.ZipFile(archive) as z:
        infos = z.infolist()
        if not infos or sum(item.file_size for item in infos) > MAX_SOURCE_BYTES:
            raise ValueError("安装包为空或解压后文件过大")
        root_name = None
        seen = set()
        files = {}
        for item in infos:
            parts = _validate_relative_path(item.orig_filename, directory=item.is_dir())
            if root_name is None:
                root_name = parts[0]
                if expected_root is not None and root_name != expected_root:
                    raise ValueError("安装包根目录与锁定提交不匹配")
            elif parts[0] != root_name:
                raise ValueError("安装包包含多个根目录")
            normalized = "/".join(parts)
            if normalized in seen:
                raise ValueError("安装包包含重复路径")
            seen.add(normalized)
            if item.flag_bits & 0x1:
                raise ValueError("安装包包含加密文件")
            file_type = stat.S_IFMT(item.external_attr >> 16)
            if item.is_dir():
                if file_type not in (0, stat.S_IFDIR):
                    raise ValueError("安装包包含非常规目录")
                continue
            if file_type not in (0, stat.S_IFREG):
                raise ValueError("安装包包含非常规文件")
            relative = "/".join(parts[1:])
            if not relative:
                raise ValueError("安装包根目录格式无效")
            files[relative] = item
        for relative in files:
            parts = relative.split("/")
            for index in range(1, len(parts)):
                if "/".join(parts[:index]) in files:
                    raise ValueError("安装包文件路径冲突")
    return root_name, files


def _verify_archive(archive, resolution, tree):
    """Verify every ZIP file against the Git blob SHA-1 in the pinned tree."""
    _validate_sha(resolution.commit, "GitHub 提交")
    _validate_sha(resolution.tree, "GitHub 文件树")
    expected_root = f"{GITHUB_REPOSITORY.rsplit('/', 1)[-1]}-{resolution.commit}"
    _, files = _archive_layout(archive, expected_root)
    if set(files) != set(tree):
        raise ValueError("安装包文件与 GitHub 提交树不一致")
    with zipfile.ZipFile(archive) as z:
        total = 0
        for relative, item in files.items():
            blob = hashlib.sha1()
            blob.update(b"blob " + str(item.file_size).encode("ascii") + b"\0")
            size = 0
            with z.open(item) as stream:
                while True:
                    chunk = stream.read(65536)
                    if not chunk:
                        break
                    size += len(chunk)
                    total += len(chunk)
                    if total > MAX_SOURCE_BYTES:
                        raise ValueError("解压后文件过大")
                    blob.update(chunk)
            if size != item.file_size:
                raise ValueError("安装包文件不完整")
            if blob.hexdigest() != tree[relative]:
                raise ValueError("安装包内容与 GitHub 提交树校验失败")


def _download_archive(url, partial):
    """Download one bounded archive and return its SHA256; reject truncation."""
    digest = hashlib.sha256()
    total = 0
    with urlopen(Request(url, headers={"User-Agent": "OCU-updater"}), timeout=15) as response, partial.open("wb") as output:
        declared = _declared_length(response, MAX_ARCHIVE_BYTES, "安装包")
        while True:
            chunk = response.read(65536)
            if not chunk:
                break
            if not isinstance(chunk, (bytes, bytearray)):
                raise ValueError("安装包下载响应无效")
            total += len(chunk)
            if total > MAX_ARCHIVE_BYTES or (declared is not None and total > declared):
                raise ValueError("安装包过大或长度无效，停止下载")
            output.write(chunk)
            digest.update(chunk)
    if declared is not None and total != declared:
        raise ValueError("安装包下载不完整")
    return digest.hexdigest()


def _existing_archive_record(folder, resolution):
    checksum_path = folder / "source.zip.sha256"
    metadata_path = folder / "source.zip.json"
    if not checksum_path.exists() and not metadata_path.exists():
        return None
    if not checksum_path.is_file() or not metadata_path.is_file():
        raise ValueError("安装包校验记录不完整")
    match = re.fullmatch(r"([0-9a-f]{64})  source\.zip\n?", checksum_path.read_text(encoding="ascii"))
    if not match:
        raise ValueError("安装包 SHA256 记录无效")
    digest = match[1]
    try:
        record = json.loads(metadata_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError("安装包校验记录无效") from exc
    if (not isinstance(record, dict) or record.get("format") != 1
            or record.get("archive") != "source.zip" or record.get("sha256") != digest
            or record.get("commit") != resolution.commit or record.get("tree") != resolution.tree):
        raise ValueError("安装包校验记录与更新来源不匹配")
    return digest


def _record_archive(folder, resolution, digest):
    checksum_path = folder / "source.zip.sha256"
    metadata_path = folder / "source.zip.json"
    checksum_tmp = folder / "source.zip.sha256.tmp"
    metadata_tmp = folder / "source.zip.json.tmp"
    record = dict(format=1, archive="source.zip", sha256=digest,
                  commit=resolution.commit, tree=resolution.tree)
    checksum_tmp.write_text(f"{digest}  source.zip\n", encoding="ascii")
    metadata_tmp.write_text(json.dumps(record, sort_keys=True) + "\n", encoding="utf-8")
    checksum_tmp.replace(checksum_path)
    metadata_tmp.replace(metadata_path)


def _extract_project(folder, archive, attempt, index, expected_version):
    root = Path(tempfile.mkdtemp(prefix=f"source-{attempt}-{index}-", dir=str(folder)))
    try:
        with zipfile.ZipFile(archive) as z:
            z.extractall(root)
        projects = list(root.glob("*/pyproject.toml"))
        if len(projects) != 1:
            raise ValueError("安装包缺少唯一项目元数据")
        project = projects[0].resolve().parent
        if root.resolve() not in project.parents:
            raise ValueError("安装包路径不安全")
        text = (project / "pyproject.toml").read_text(encoding="utf-8")
        match = re.search(r'^version\s*=\s*"(\d+\.\d+\.\d+)"', text, re.M)
        if not match:
            raise ValueError("安装包版本无效")
        version = match[1]
        if version_tuple(version) < version_tuple(__version__):
            raise ValueError("版本低于当前版本，拒绝降级")
        if expected_version is not None and version_tuple(version) != version_tuple(expected_version):
            raise ValueError("安装包版本与校验目标不一致")
        init = project / "src" / "opencode_usage" / "__init__.py"
        if not init.is_file():
            raise ValueError("安装包缺少包版本元数据")
        init_match = re.search(r'^__version__\s*=\s*["\'](\d+\.\d+\.\d+)["\']', init.read_text(encoding="utf-8"), re.M)
        if not init_match or init_match[1] != version:
            raise ValueError("安装包版本元数据不一致")
        return project
    except Exception:
        shutil.rmtree(root, ignore_errors=True)
        raise


def download_source(folder, expected_version=None):
    """Resolve once, then retry only commit-pinned, tree-verified ZIP downloads."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    if expected_version is not None:
        version_tuple(expected_version)
    try:
        resolution = resolve_update()
        tree = fetch_update_tree(resolution)
        recorded_digest = _existing_archive_record(folder, resolution)
    except (OSError, ValueError, HTTPException) as exc:
        raise OSError(f"无法锁定并校验更新来源：{exc}") from exc
    last = None
    for attempt in range(2):
        for index, template in enumerate(ARCHIVE_URLS):
            partial = folder / "source.zip.part"
            try:
                notice(f"下载源码 · 第 {attempt + 1}/2 轮")
                url = template.format(commit=resolution.commit)
                digest = _download_archive(url, partial)
                if recorded_digest is not None and digest != recorded_digest:
                    raise ValueError("安装包 SHA256 与已校验记录不一致")
                _verify_archive(partial, resolution, tree)
                project = _extract_project(folder, partial, attempt, index, expected_version)
                partial.replace(folder / "source.zip")
                _record_archive(folder, resolution, digest)
                notice(f"源码校验通过 · 提交 {resolution.commit}\nZIP SHA256 {digest}", "ok")
                return project
            except (OSError, ValueError, zipfile.BadZipFile, zipfile.LargeZipFile,
                    HTTPException, EOFError, NotImplementedError, zlib.error) as exc:
                last = exc
                try:
                    partial.unlink(missing_ok=True)
                except OSError:
                    pass
                notice(f"当前通道下载未成功：{exc}", "warn")
    raise OSError(f"所有 HTTPS 下载通道均失败：{last}")


VERIFY_CODE = r'''import os, re, subprocess, sys, zipfile
from pathlib import Path
wheel = Path(sys.argv[1])
with zipfile.ZipFile(wheel) as archive:
    names = [name for name in archive.namelist() if name.endswith('.dist-info/METADATA')]
    if len(names) != 1:
        raise SystemExit('安装包元数据无效')
    metadata = archive.read(names[0]).decode('utf-8')
match = re.search(r'^Version:\s*(\S+)\s*$', metadata, re.M)
if not match:
    raise SystemExit('安装包版本无效')
expected = match.group(1)
env = dict(os.environ)
env.pop('PYTHONPATH', None)
result = subprocess.run([sys.executable, '-m', 'opencode_usage', '--version'], cwd=wheel.parent,
                        env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                        text=True, errors='replace')
parts = result.stdout.strip().split()
if result.returncode or not parts or parts[-1] != expected:
    print('安装后版本校验失败：' + result.stdout.strip(), file=sys.stderr)
    raise SystemExit(1)
'''


def verify_installation(wheel):
    """Verify the installed entry point from outside the source checkout."""
    wheel = Path(wheel).resolve()
    env = dict(os.environ)
    env.pop('PYTHONPATH', None)
    result = subprocess.run([sys.executable, '-c', VERIFY_CODE, str(wheel)], cwd=wheel.parent,
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, errors='replace')
    if result.returncode:
        raise OSError('安装后版本校验失败：' + result.stdout.strip())


def _publish_windows_pending(pointer, record):
    """Publish complete bytes on the workspace volume, without replacing a pending update."""
    pointer.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f'.{pointer.name}-', dir=pointer.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, 'wb') as output:
            output.write(record)
            output.flush()
            os.fsync(output.fileno())
        if pointer.exists():
            raise FileExistsError(f'已有待处理的更新，未覆盖 {pointer}')
        original = temporary.lstat()
        # Unlike replace(), rename() on Windows refuses a creation racing this check.
        temporary.rename(pointer)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return original


def _remove_pending(pointer, record, original):
    # Check both the unique stage in the record and the file's identity before unlinking.
    try:
        info = pointer.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_size != len(record) or pointer.read_bytes() != record
                or not os.path.samestat(original, pointer.lstat())):
            return False
        pointer.unlink()
    except FileNotFoundError:
        return False
    return True


def _start_windows_worker(package, command, home, mode):
    # The entrypoint executable may be locked until this process exits. Worker
    # code and its wheel must outlive the build directory once Popen succeeds.
    with ExitStack() as rollback:
        stage = Path(tempfile.mkdtemp(prefix='ocu-install-'))
        rollback.callback(cleanup_stage, stage)
        wheel = stage / package.name
        shutil.copy2(package, wheel)
        script = stage / 'install.py'
        script.write_text(WINDOWS_WORKER.replace('__VERIFY_CODE__', repr(VERIFY_CODE)), encoding='utf-8')
        log = stage / 'update.log'
        record = json.dumps({'stage': str(stage), 'mode': mode}).encode('utf-8')
        with log.open('wb') as output:
            pointer = state_path(home, 'pending-update.json')
            original = _publish_windows_pending(pointer, record)
            rollback.callback(_remove_pending, pointer, record, original)
            subprocess.Popen([sys.executable, str(script), str(os.getpid()), *command, str(wheel)],
                             stdout=output, stderr=output,
                             creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS)
            rollback.pop_all()  # The detached worker now owns the stage and pending record.
    notice(f'安装包已准备，退出 OCU 后开始安装。结果日志：{log}')
    notice(f'如需手动重试："{sys.executable}" -m pip install --force-reinstall "{wheel}"')
    return True


def install(home=None, mode=None, cleanup_result=None):
    if mode is not None and mode not in ('overwrite', 'archive'):
        raise ValueError('请选择覆盖或归档')
    if getattr(sys, 'frozen', False):
        notice('独立可执行版本请下载新版并核对 SHA256SUMS 后替换程序；不会执行 pip 自更新。', 'warn')
        return False
    command = [sys.executable, "-m", "pip", "install", "--no-cache-dir", "--upgrade", "--force-reinstall"]
    if sys.prefix == sys.base_prefix:
        command.append("--user")
    try:
        windows = os.name == 'nt'
        if windows:
            if home is None:
                from .core import DEFAULT_LEDGER
                home = DEFAULT_LEDGER.parent
            pointer = state_path(home, 'pending-update.json')
            if pointer.exists():
                raise ValueError(f'已有待处理的更新，请退出并重启 OCU 查看上次结果；未覆盖 {pointer}')
        # Prefer an existing writable temp root selected by the OS/harness.
        with tempfile.TemporaryDirectory(prefix="ocu-update-") as tmp:
            source = download_source(Path(tmp))
            wheels = Path(tmp) / "wheels"
            build = subprocess.run([sys.executable, "-m", "pip", "wheel", "--no-cache-dir", "--no-deps", "--retries", "2", "--timeout", "15", "--wheel-dir", str(wheels), str(source)], check=False)
            if build.returncode:
                notice("构建失败，尚未替换已安装的 OCU。", "error")
                return False
            packages = list(wheels.glob("opencode_usage-*.whl"))
            if len(packages) != 1:
                raise ValueError("未生成唯一的 OCU 安装包")
            if home is not None:
                # Keep one pre-upgrade recovery point, only once there is a wheel to install.
                from .safety import backup
                backup(home, 'upgrade')
            if windows:
                return _start_windows_worker(packages[0], command, home, mode)
            result = subprocess.run(command + ["--no-index", "--no-deps", str(packages[0])], check=False)
            if result.returncode:
                notice("安装失败，请检查输出或下载源码运行 install.py；台账未清空。", "error")
                return False
            try:
                verify_installation(packages[0])
            except (OSError, ValueError) as exc:
                notice(f"程序已安装，但版本校验未通过：{exc}；未清理工作目录，请检查安装环境。", "error")
                return False
    except (OSError, ValueError) as exc:
        notice(f"更新未完成：{exc}。可下载 ZIP 后运行 install.py；本地统计不受影响。", "error")
        return False
    if home is not None and mode:
        try:
            archived = clean_workspace(home, mode)
            if cleanup_result is not None:
                cleanup_result.append(archived)
            if archived:
                notice(f'旧文件已移至 {archived}，请自行清理。', 'warn')
        except (OSError, ValueError) as exc:
            notice(f'程序已更新，但工作目录清理未完成：{exc}；请检查工作目录及 backups。', 'warn')
            if cleanup_result is not None:
                cleanup_result.append(f'清理未完成：{exc}')
    from .shell import ensure_linux_path
    ensure_linux_path()
    notice("更新完成 · 请重新运行 ocu · 台账和报表已保留", "ok")
    return True


def previous_result(home):
    """Report detached installation outcome on the next menu launch."""
    pointer = state_path(home, 'pending-update.json')
    if not pointer.exists():
        return
    try:
        original = pointer.lstat()
        record = pointer.read_bytes()
        pending = json.loads(record.decode('utf-8'))
        if not isinstance(pending, dict) or not isinstance(pending.get('stage'), str) or not pending['stage'].strip():
            raise ValueError('待安装状态格式无效')
        stage = Path(pending['stage'])
        mode = pending.get('mode')
        if mode is not None and mode not in ('overwrite', 'archive'):
            raise ValueError('待安装清理模式无效')
        result = stage/'result.txt'
        if not result.exists():
            notice(f'上次更新尚未写入结果，请稍后重试；日志：{stage / "update.log"}', 'warn')
            return
        code = result.read_text(encoding='utf-8').strip()
        if not re.fullmatch(r'-?\d+', code):
            raise ValueError('上次更新结果格式无效')
        notice('上次更新已成功完成。' if code == '0' else f'上次更新失败（{code}），可重新安装；日志：{stage / "update.log"}', 'ok' if code == '0' else 'error')
        if mode:
            notice('工作目录已保留，未执行旧版更新设置中的覆盖或归档。')
        if not _remove_pending(pointer, record, original):
            raise ValueError('待安装状态已变更，未删除')
        if code == '0':
            cleanup_stage(stage)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        notice(f'无法确认上次更新结果：{exc}，已保留待安装状态以便检查。', 'warn')


def cleanup_stage(stage):
    """Remove only recognized installer artifacts after success or before worker launch."""
    from .safety import _redirects_path  # Also recognizes Windows junctions on Python 3.9.
    stage = Path(stage)
    if not stage.is_absolute() or not stage.name.startswith('ocu-install-'):
        return
    try:
        info = stage.lstat()
        if _redirects_path(info) or not stat.S_ISDIR(info.st_mode) or stage.parent.resolve() != Path(tempfile.gettempdir()).resolve():
            return
        for item in stage.iterdir():
            if item.name in {'install.py', 'update.log', 'result.txt'} or (item.name.startswith('opencode_usage-') and item.name.endswith('.whl')):
                info = item.lstat()
                if stat.S_ISREG(info.st_mode) and not _redirects_path(info):
                    item.unlink()
        stage.rmdir()
    except OSError:
        pass


WINDOWS_WORKER = '''import ctypes
import os
import subprocess
import sys
from pathlib import Path
kernel = ctypes.windll.kernel32
kernel.OpenProcess.restype = ctypes.c_void_p
kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
kernel.CloseHandle.argtypes = [ctypes.c_void_p]
handle = kernel.OpenProcess(0x00100000, False, int(sys.argv[1]))
if handle:
    kernel.WaitForSingleObject(handle, 0xFFFFFFFF)
    kernel.CloseHandle(handle)
result = subprocess.run(sys.argv[2:-1] + ['--no-index', '--no-deps', sys.argv[-1]])
env = dict(os.environ)
env.pop('PYTHONPATH', None)
verified = subprocess.run([sys.executable, '-c', __VERIFY_CODE__, sys.argv[-1]],
                          cwd=Path(sys.argv[-1]).parent, env=env)
code = result.returncode or verified.returncode
Path(__file__).with_name('result.txt').write_text(str(code), encoding='utf-8')
print('Update exit code:', code, flush=True)
'''
