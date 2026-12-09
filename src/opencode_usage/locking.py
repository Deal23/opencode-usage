"""Process-scoped advisory workspace lock, released by the OS after a crash."""
from contextlib import contextmanager
from pathlib import Path
import os
import stat


class WorkspaceLockBusy(ValueError):
    """Another process owns the workspace lock."""


def _open_lock(path):
    """Open only a regular lock file, never following a symlink."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        info = None
    if info is not None and not stat.S_ISREG(info.st_mode):
        raise ValueError(f'工作目录锁文件不可用，请检查普通文件：{path}')
    flags = os.O_RDWR | os.O_CREAT
    flags |= getattr(os, 'O_CLOEXEC', 0)
    flags |= getattr(os, 'O_NOFOLLOW', 0)
    try:
        fd = os.open(path, flags, 0o600)
    except OSError as exc:
        raise ValueError(f'工作目录锁文件不可用，请检查普通文件：{path}') from exc
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f'工作目录锁文件不可用，请检查普通文件：{path}')
        return os.fdopen(fd, 'r+b')
    except Exception:
        os.close(fd)
        raise


@contextmanager
def workspace_lock(home):
    home = Path(home)
    home.mkdir(parents=True, exist_ok=True)
    path = home / '.ocusage.lock'
    with _open_lock(path) as handle:
        handle.seek(0, 2)
        if handle.tell() == 0:
            handle.write(b'0')
            handle.flush()
        handle.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise WorkspaceLockBusy(f'工作目录已被其他 OCU 进程使用，请先退出另一个窗口：{home}') from exc
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == 'nt':
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
